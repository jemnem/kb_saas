"""MVP6 Stage 6 集成测试：查询异步 job（202+job_id 提交、后台生成落库、GET 轮询）
+ SSE 解耦为订阅转发（断开只断转发、生成继续完整落库——待解决问题 §2.1 回归锁）。

成本控制：生成段全部 monkeypatch 短路（retrieve_citations / stream_answer /
registry.get），限流、配额、job 状态机、落库、归属校验走真链路，不烧 LLM。

断连测试用真实 uvicorn（lifespan="off"，复用 app_runtime 的 pool/registry）：
httpx 的 ASGITransport 会缓冲完整响应体（app 跑完才返回），无法模拟中途断开，
必须真端口真 TCP 断连才能验证"转发层取消、后台任务存活"。

纪律：所有提交 job 的用例必须在 mock 还生效时轮询到终态——monkeypatch 还原后
后台任务若仍在跑会调真实管线烧 LLM。
"""

from __future__ import annotations

import asyncio
import json
import uuid

import httpx
import pytest
import uvicorn

from app.config import settings
from app.repos import query_job_repo
from app.services import query_service

# ---------- 工具 ----------


@pytest.fixture
def tweak_settings():
    """压 Settings（frozen dataclass）单项配置，用例结束自动还原
    （与 test_rate_limit_headers.py 同款）。"""
    saved: dict[str, object] = {}

    def _set(name: str, value: object) -> None:
        if name not in saved:
            saved[name] = getattr(settings, name)
        object.__setattr__(settings, name, value)

    yield _set
    for name, old in saved.items():
        object.__setattr__(settings, name, old)


_CITS = {
    "chunks": [{"chunk_id": "c1", "file_path": "a.md", "snippet": "chunk 原文"}],
    "entities": [
        {"entity_name": "限流", "entity_type": "concept", "description": "d", "source_id": "c1"}
    ],
    "relationships": [],
}


def _mock_pipeline(
    monkeypatch,
    *,
    tokens: list[str],
    delay: float = 0.0,
    hold: asyncio.Event | None = None,
    error_at: int | None = None,
) -> None:
    """短路生成段：citations 固定材料；token 按脚本吐出。

    hold：首个 token 后挂起（可稳定观察 running 态）；error_at：第 N 个
    token 后抛 RuntimeError（failed 路径）；delay：token 间隔秒（断连测试）。
    """
    async def fake_citations(registry, rag, workspace, query, history, opts=None):
        cits = {
            "chunks": [dict(c) for c in _CITS["chunks"]],
            "entities": [dict(e) for e in _CITS["entities"]],
            "relationships": [dict(r) for r in _CITS["relationships"]],
        }
        return cits, query_service.build_query_param(opts, history)

    async def fake_stream(registry, rag, workspace, query, param):
        for i, t in enumerate(tokens):
            yield t
            if hold is not None and i == 0:
                await hold.wait()
            if error_at is not None and i + 1 >= error_at:
                raise RuntimeError("mock 生成爆炸")
            if delay:
                await asyncio.sleep(delay)

    monkeypatch.setattr(query_service, "retrieve_citations", fake_citations)
    monkeypatch.setattr(query_service, "stream_answer", fake_stream)


def _mock_registry_get(app, monkeypatch) -> None:
    """registry.get 短路（不建真实 LightRAG 实例；生成段已 mock，rag 无人用）。"""
    registry = app.state.registry

    async def fake_get(ws):
        return None

    monkeypatch.setattr(registry, "get", fake_get)


async def _new_kb(client: httpx.AsyncClient, headers: dict, name: str) -> str:
    r = await client.post("/kb", headers=headers, json={"name": name, "language": "en"})
    assert r.status_code == 201, r.text
    return r.json()["id"]


async def _register(client: httpx.AsyncClient) -> dict:
    from tests.conftest import TEST_CODE, request_email_code

    name = f"j_{uuid.uuid4().hex[:10]}"
    email = f"{name}@example.org"
    await request_email_code(client, email)
    r = await client.post(
        "/auth/register",
        json={"email": email, "code": TEST_CODE, "username": name, "password": "passw0rd123"},
    )
    assert r.status_code == 201, r.text
    return {"headers": {"Authorization": f"Bearer {r.json()['access_token']}"}}


async def _poll_job(
    client: httpx.AsyncClient, headers: dict, job_id: str, *, want: str | None = None,
    timeout_s: float = 15.0,
) -> dict:
    """轮询 job 到 want 状态（None = 只取一次当前态）。超时带最后状态报错。"""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout_s
    last: dict | None = None
    while True:
        r = await client.get(f"/queries/{job_id}", headers=headers)
        assert r.status_code == 200, r.text
        last = r.json()
        if want is None or last["status"] == want:
            return last
        assert loop.time() < deadline, f"轮询超时（want={want}）：{last}"
        await asyncio.sleep(0.05)


async def _submit_job(client: httpx.AsyncClient, headers: dict, kb_id: str, **body) -> httpx.Response:
    payload = {"query": "测试问题", **body}
    return await client.post(f"/kb/{kb_id}/query/job", headers=headers, json=payload)


# ---------- 测试 1：提交 202 + job_id + pending ----------


async def test_submit_202_and_lifecycle(client, app_runtime, owner, monkeypatch):
    """提交 202（三元组 pending）→ 轮询 pending → running → completed。

    pending/running 用双闸门确定性观察（mark_running 闸门 + 生成 hold 事件）；
    completed 断言 answer 全量 + citations 结构 + job 行回填完整。
    """
    _app, pool = app_runtime
    H = owner["headers"]
    kb_id = await _new_kb(client, H, "job 生命周期库")
    _mock_registry_get(_app, monkeypatch)
    gen_hold = asyncio.Event()
    _mock_pipeline(monkeypatch, tokens=["第一", "第二"], hold=gen_hold)

    # 闸门 mark_running：任务在此等待 → pending 态可确定性观察
    run_gate = asyncio.Event()
    orig_mark_running = query_job_repo.mark_running

    async def gated_mark_running(db, *, job_id):
        await run_gate.wait()
        await orig_mark_running(db, job_id=job_id)

    monkeypatch.setattr(query_job_repo, "mark_running", gated_mark_running)

    try:
        r = await _submit_job(client, H, kb_id)
        assert r.status_code == 202, r.text
        body = r.json()
        assert set(body) == {"job_id", "status", "conversation_id"}
        assert body["status"] == "pending"
        job_id = body["job_id"]
        assert uuid.UUID(job_id)  # 合法 UUID

        # pending：只有状态三元组，无 answer/citations/error
        got = await _poll_job(client, H, job_id, want="pending")
        assert set(got) == {"job_id", "status", "conversation_id"}

        # 放行 → running（生成在首个 token 后挂起，running 态稳定）
        run_gate.set()
        got = await _poll_job(client, H, job_id, want="running")
        assert set(got) == {"job_id", "status", "conversation_id"}

        # 放行生成 → completed：answer 全量拼接 + citations 结构存在
        gen_hold.set()
        got = await _poll_job(client, H, job_id, want="completed")
        assert got["answer"] == "第一第二"
        assert got["citations"]["chunks"][0]["chunk_id"] == "c1"
        assert got["conversation_id"] == body["conversation_id"]

        # 幂等：再轮询一次结果不变（读消息表，单一事实来源）
        again = await client.get(f"/queries/{job_id}", headers=H)
        assert again.json()["answer"] == "第一第二"

        # job 行回填：assistant_message_id + started_at/finished_at 记账完整
        row = await pool.fetchrow(
            "SELECT status, assistant_message_id, started_at, finished_at "
            "FROM query_job WHERE id = $1::uuid",
            uuid.UUID(job_id),
        )
        assert row["status"] == "completed"
        assert row["assistant_message_id"] is not None
        assert row["started_at"] is not None and row["finished_at"] is not None
    finally:
        run_gate.set()
        gen_hold.set()


# ---------- 测试 1 续：限流 / 配额 429 带头族（Stage 2 契约回归） ----------


async def test_job_rate_limit_429_headers(client, app_runtime, owner, tweak_settings):
    """分钟窗口压到 1：首次 404 消耗窗口计数（限流先于会话校验），第二次 429
    带完整头族 + RATE_LIMITED body——与 SSE 路径行为一致。"""
    _app, pool = app_runtime
    tweak_settings("rate_limit_query_per_minute", 1)
    H = owner["headers"]
    kb_id = await _new_kb(client, H, "job 限流头库")
    try:
        ghost = "ghost_" + uuid.uuid4().hex[:20]
        r404 = await _submit_job(client, H, kb_id, session_id=ghost)
        assert r404.status_code == 404

        r = await _submit_job(client, H, kb_id)
        assert r.status_code == 429, r.text
        assert 1 <= int(r.headers["retry-after"]) <= 60
        assert r.headers["ratelimit-limit"] == "1"
        assert r.headers["ratelimit-remaining"] == "0"
        assert int(r.headers["ratelimit-reset"]) == int(r.headers["retry-after"])
        body = r.json()
        assert set(body) == {"code", "message", "requestId"}
        assert body["code"] == "RATE_LIMITED"

        # 被拒请求不消耗窗口计数（回滚语义与 Stage 2 一致）
        n = await pool.fetchval(
            "SELECT count FROM rate_limit_window WHERE tenant_id=$1 AND kind='query'",
            owner["tenant_id"],
        )
        assert n == 1
    finally:
        await pool.execute("DELETE FROM rate_limit_window WHERE tenant_id=$1", owner["tenant_id"])


async def test_job_quota_429_headers(client, app_runtime, owner, tweak_settings):
    """日配额压到 1：账本直插 1 次 → 提交 job 429 带头族（Retry-After 距次日 0 点）。"""
    _app, pool = app_runtime
    tweak_settings("quota_query_per_day", 1)
    H = owner["headers"]
    kb_id = await _new_kb(client, H, "job 日配额头库")
    try:
        await pool.execute(
            "INSERT INTO usage_counter (tenant_id, day, kind, user_id, count) "
            "VALUES ($1, CURRENT_DATE, 'query', $2, 1)",
            owner["tenant_id"], owner["user_id"],
        )
        r = await _submit_job(client, H, kb_id)
        assert r.status_code == 429, r.text
        assert 1 <= int(r.headers["retry-after"]) <= 86400
        assert r.headers["ratelimit-limit"] == "1"
        assert r.headers["ratelimit-remaining"] == "0"
        body = r.json()
        assert body["code"] == "RATE_LIMITED"
    finally:
        await pool.execute("DELETE FROM usage_counter WHERE tenant_id=$1", owner["tenant_id"])


# ---------- 测试 1 续：轮询端点限流（Stage 7 用户决策：poll 30/min） ----------


async def test_poll_rate_limit_429_headers(client, app_runtime, owner, monkeypatch, tweak_settings):
    """poll 窗口压到 1：归属校验（404）不烧窗口 → 首次轮询 200 计数 → 第二次
    429 带完整头族 + RATE_LIMITED（kind=poll 独立窗口，与提交限流同账本不同类）。

    任务完成等待走 DB 直查（不经过 HTTP 轮询，不烧 poll 窗口）；monkeypatch
    还原前 job 已到终态，后台任务不会漏进真实管线烧 LLM。
    """
    _app, pool = app_runtime
    H = owner["headers"]
    kb_id = await _new_kb(client, H, "轮询限流库")
    _mock_registry_get(_app, monkeypatch)
    _mock_pipeline(monkeypatch, tokens=["答"])
    tweak_settings("rate_limit_poll_per_minute", 1)

    async def _poll_count() -> int | None:
        return await pool.fetchval(
            "SELECT count FROM rate_limit_window WHERE tenant_id=$1 AND kind='poll'",
            owner["tenant_id"],
        )

    try:
        r = await _submit_job(client, H, kb_id)
        assert r.status_code == 202, r.text
        job_id = r.json()["job_id"]

        # 先归属校验：幽灵 job_id 404 不创建 poll 窗口（参数级 404 不烧窗口）
        r404 = await client.get(f"/queries/{uuid.uuid4()}", headers=H)
        assert r404.status_code == 404
        assert await _poll_count() is None, "404 不应计 poll 窗口"

        # 等后台任务到终态（DB 直查），首次轮询即幂等返回 completed
        loop = asyncio.get_running_loop()
        deadline = loop.time() + 15
        while True:
            status = await pool.fetchval(
                "SELECT status FROM query_job WHERE id=$1::uuid", uuid.UUID(job_id),
            )
            if status == "completed":
                break
            assert loop.time() < deadline, f"job 未按时完成：{status}"
            await asyncio.sleep(0.05)

        # 首次轮询 200：poll 窗口计数 +1（enforce 独立事务先提交）
        r200 = await client.get(f"/queries/{job_id}", headers=H)
        assert r200.status_code == 200, r200.text
        assert r200.json()["answer"] == "答"
        assert await _poll_count() == 1

        # 第二次：同窗口第 2 次 → 429 + 完整头族（Stage 2 契约）+ RATE_LIMITED
        r = await client.get(f"/queries/{job_id}", headers=H)
        assert r.status_code == 429, r.text
        assert 1 <= int(r.headers["retry-after"]) <= 60
        assert r.headers["ratelimit-limit"] == "1"
        assert r.headers["ratelimit-remaining"] == "0"
        assert int(r.headers["ratelimit-reset"]) == int(r.headers["retry-after"])
        body = r.json()
        assert set(body) == {"code", "message", "requestId"}
        assert body["code"] == "RATE_LIMITED"

        # 被拒请求不消耗窗口计数（回滚语义与提交限流一致）
        assert await _poll_count() == 1
    finally:
        await pool.execute("DELETE FROM rate_limit_window WHERE tenant_id=$1", owner["tenant_id"])


# ---------- 测试 1 续：kb 越权 403、session 404 ----------


async def test_job_kb_forbidden_and_session_404(client, app_runtime, owner):
    """他人 kb 提交 job → 403（跨租户不回 404，Stage 2 决策）；幽灵 session → 404。"""
    H = owner["headers"]
    kb_id = await _new_kb(client, H, "job 越权库")
    other = await _register(client)

    r = await _submit_job(client, other["headers"], kb_id)
    assert r.status_code == 403, r.text

    ghost = "ghost_" + uuid.uuid4().hex[:20]
    r = await _submit_job(client, H, kb_id, session_id=ghost)
    assert r.status_code == 404, r.text


# ---------- 测试 3：落库完整性（completed 后历史含完整 assistant + citations） ----------


async def test_completed_full_history_persisted(client, app_runtime, owner, monkeypatch):
    """completed 后会话历史含完整（不截断）assistant 消息 + citations 快照。"""
    _app, pool = app_runtime
    H = owner["headers"]
    kb_id = await _new_kb(client, H, "job 落库完整性库")
    _mock_registry_get(_app, monkeypatch)
    _mock_pipeline(monkeypatch, tokens=["甲段。", "乙段。", "丙段。"])

    r = await _submit_job(client, H, kb_id)
    assert r.status_code == 202
    job_id = r.json()["job_id"]

    got = await _poll_job(client, H, job_id, want="completed")
    conv_id = got["conversation_id"]

    r = await client.get(f"/kb/{kb_id}/sessions/{conv_id}/messages", headers=H)
    assert r.status_code == 200
    msgs = r.json()
    assert [m["role"] for m in msgs] == ["user", "assistant"]
    assert msgs[0]["content"] == "测试问题"
    # 完整不截断：三个 token 全量拼接
    assert msgs[1]["content"] == "甲段。乙段。丙段。"
    assert msgs[1]["citations"]["chunks"][0]["chunk_id"] == "c1"
    assert msgs[1]["citations"]["entities"][0]["entity_name"] == "限流"
    assert msgs[0]["citations"] is None  # user 消息恒无材料


# ---------- 测试 4：failed 路径 ----------


async def test_failed_job_error_and_no_assistant_message(client, app_runtime, owner, monkeypatch):
    """mock 生成异常 → failed + error；轮询 200 不 500；user 已落 assistant 不落。"""
    _app, pool = app_runtime
    H = owner["headers"]
    kb_id = await _new_kb(client, H, "job 失败路径库")
    _mock_registry_get(_app, monkeypatch)
    _mock_pipeline(monkeypatch, tokens=["半段"], error_at=1)

    r = await _submit_job(client, H, kb_id)
    assert r.status_code == 202
    job_id = r.json()["job_id"]
    conv_id = r.json()["conversation_id"]

    got = await _poll_job(client, H, job_id, want="failed")
    assert set(got) == {"job_id", "status", "conversation_id", "error"}
    assert got["error"] == "查询处理失败，请稍后重试"

    # 孤儿 user 消息属预期（与现状一致）；assistant 不落
    r = await client.get(f"/kb/{kb_id}/sessions/{conv_id}/messages", headers=H)
    msgs = r.json()
    assert [m["role"] for m in msgs] == ["user"]

    # 终态不可覆盖：completed 前置条件让 failed 行稳定在 failed
    again = await client.get(f"/queries/{job_id}", headers=H)
    assert again.json()["status"] == "failed"


# ---------- 测试 9：配额计费位置（提交即计，失败不退） ----------


async def test_quota_consumed_at_submit(client, app_runtime, owner, monkeypatch):
    """提交即计：202 返回时 usage_counter 已 +1；提交后立即失败也不退。"""
    _app, pool = app_runtime
    H = owner["headers"]
    kb_id = await _new_kb(client, H, "job 配额提交即计库")
    _mock_registry_get(_app, monkeypatch)
    _mock_pipeline(monkeypatch, tokens=["半段"], error_at=1)  # 生成必失败

    r = await _submit_job(client, H, kb_id)
    assert r.status_code == 202, r.text  # 429 没发生 = 配额判定通过且已计数

    # 关键断言：响应返回时（生成尚未失败）计数已在账
    n = await pool.fetchval(
        "SELECT count FROM usage_counter WHERE tenant_id=$1 AND kind='query'",
        owner["tenant_id"],
    )
    assert n == 1, f"提交即计：预期 1，实际 {n}"

    await _poll_job(client, H, r.json()["job_id"], want="failed")
    n = await pool.fetchval(
        "SELECT count FROM usage_counter WHERE tenant_id=$1 AND kind='query'",
        owner["tenant_id"],
    )
    assert n == 1, "失败不退：计数不应随 job 失败回滚"


# ---------- 测试 7：归属隔离 ----------


async def test_job_ownership_isolation(client, app_runtime, owner, monkeypatch):
    """他人 job_id → 404（不暴露存在性）；他人 kb 提交 → 403；幽灵 job_id → 404。"""
    _app, pool = app_runtime
    H = owner["headers"]
    kb_id = await _new_kb(client, H, "job 归属隔离库")
    _mock_registry_get(_app, monkeypatch)
    _mock_pipeline(monkeypatch, tokens=["答"])

    r = await _submit_job(client, H, kb_id)
    job_id = r.json()["job_id"]

    other = await _register(client)
    # 他人轮询 → 404
    r = await client.get(f"/queries/{job_id}", headers=other["headers"])
    assert r.status_code == 404, r.text
    # 幽灵 job_id → 404
    r = await client.get(f"/queries/{uuid.uuid4()}", headers=H)
    assert r.status_code == 404, r.text
    # 非法 UUID → 404（不让 asyncpg 报 500）
    r = await client.get("/queries/not-a-uuid", headers=H)
    assert r.status_code == 404, r.text
    # 他人 kb 提交 → 403
    r = await _submit_job(client, other["headers"], kb_id)
    assert r.status_code == 403, r.text

    # 纪律：mock 还原前轮询到终态，防后台任务漏进真实管线
    await _poll_job(client, H, job_id, want="completed")


# ---------- 测试 8：重启扫尾 fail_stale ----------


async def test_fail_stale_marks_interrupted_jobs(client, app_runtime, owner):
    """构造 pending/running/completed 三行 → fail_stale：未终态全部置 failed
    + 固定文案，completed 不受影响。"""
    _app, pool = app_runtime
    tenant = uuid.UUID(owner["tenant_id"])
    user = uuid.UUID(owner["user_id"])
    kb = uuid.uuid4()

    async def _insert(status: str) -> str:
        return str(
            await pool.fetchval(
                "INSERT INTO query_job (tenant_id, user_id, kb_id, conversation_id, status) "
                "VALUES ($1, $2, $3, $4, $5) RETURNING id::text",
                tenant, user, kb, uuid.uuid4(), status,
            )
        )

    running_id = await _insert("running")
    pending_id = await _insert("pending")
    completed_id = await _insert("completed")

    n = await query_job_repo.fail_stale(pool)
    assert n >= 2

    rows = await pool.fetch(
        "SELECT id::text AS id, status, error FROM query_job "
        "WHERE id = ANY($1::uuid[])",
        [uuid.UUID(running_id), uuid.UUID(pending_id), uuid.UUID(completed_id)],
    )
    by_id = {r["id"]: r for r in rows}
    assert by_id[running_id]["status"] == "failed"
    assert by_id[running_id]["error"] == "服务重启，任务中断"
    assert by_id[pending_id]["status"] == "failed"
    assert by_id[completed_id]["status"] == "completed"  # 终态不受扫尾影响
    assert by_id[completed_id]["error"] is None


# ---------- 测试 5：SSE 断连（转发停止、生成继续、消息完整） ----------


async def test_sse_disconnect_job_still_completes(client, app_runtime, owner, monkeypatch):
    """§2.1 回归锁：SSE 读若干 token 后主动断开 → 转发停止但后台任务继续
    → job completed、会话历史含完整回答（重构前这里是"半截回复"）。

    必须真实 uvicorn + 真 TCP 断连：ASGITransport 缓冲完整响应体，模拟不了
    中途断开。服务以 lifespan="off" 挂当前事件循环（复用 pool/registry）。
    """
    _app, pool = app_runtime
    H = owner["headers"]
    kb_id = await _new_kb(client, H, "job 断连回归库")
    _mock_registry_get(_app, monkeypatch)
    toks = [f"第{i}片。" for i in range(30)]
    full = "".join(toks)
    _mock_pipeline(monkeypatch, tokens=toks, delay=0.05)

    config = uvicorn.Config(
        _app, host="127.0.0.1", port=0, lifespan="off",
        log_level="warning", access_log=False,
    )
    server = uvicorn.Server(config)
    server_task = asyncio.create_task(server.serve())
    try:
        for _ in range(100):  # 最多等 5s 启动
            if server.started:
                break
            await asyncio.sleep(0.05)
        assert server.started, "uvicorn 未能在 5s 内启动"
        port = server.servers[0].sockets[0].getsockname()[1]

        seen: list[str] = []
        sid = None
        async with httpx.AsyncClient(
            base_url=f"http://127.0.0.1:{port}", timeout=30.0, trust_env=False,
        ) as real:
            async with real.stream(
                "POST", f"/kb/{kb_id}/query", headers=H, json={"query": "断连也要完整"},
            ) as resp:
                assert resp.status_code == 200
                assert resp.headers["content-type"].startswith("text/event-stream")
                event = None
                async for line in resp.aiter_lines():
                    if line.startswith("event: "):
                        event = line[7:]
                    elif line.startswith("data: ") and event:
                        d = json.loads(line[6:])
                        if event == "meta":
                            sid = d["session_id"]
                        elif event == "token":
                            seen.append(d["content"])
                            if len(seen) >= 3:
                                break  # 主动断开：退出 stream context → TCP FIN
        # 断开时确实只读到了部分 token（否则测试失去意义）
        assert sid is not None
        assert 0 < len(seen) < len(toks), f"应在断开前只读到部分 token，实际 {len(seen)}"

        # 后台任务继续推进 → job completed（进度条：先见 running/终态均可，等 completed）
        job_id = await pool.fetchval(
            "SELECT id::text FROM query_job WHERE conversation_id = $1::uuid", uuid.UUID(sid),
        )
        assert job_id, "SSE 路径也应产物化出 job 行"
        got = await _poll_job(client, H, job_id, want="completed", timeout_s=20)
        assert got["answer"] == full, "断开后回答应完整而非半截"

        # 会话历史完整（§2.1 期望行为：下次访问自动带上完整历史）
        r = await client.get(f"/kb/{kb_id}/sessions/{sid}/messages", headers=H)
        msgs = r.json()
        assistant = [m for m in msgs if m["role"] == "assistant"]
        assert assistant and assistant[-1]["content"] == full
        assert assistant[-1]["citations"]["chunks"][0]["chunk_id"] == "c1"
    finally:
        server.should_exit = True
        await asyncio.wait_for(server_task, timeout=10)
