"""MVP6 Stage 4（MCP Server）集成测试：测试计划 9 条（第 9 条由全量回归承担）。

形态：mcp SDK 客户端（ClientSession + streamablehttp_client）经 httpx ASGI
传输直打真实 app（无外部进程）；HTTP 层断言（401 等）用裸 httpx ASGI 客户端。
成本控制：kb_query 的检索与生成段 monkeypatch 短路（限流/配额/落库是真链路），
上传走真实 doc_service 链路（入队不轮询终态）。
"""

from __future__ import annotations

import base64
import json
import uuid

import httpx
import pytest
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

from tests.conftest import TEST_CODE, request_email_code

_MCP_URL = "http://testserver/mcp"

_EXPECTED_TOOLS = {"kb_list_kbs", "kb_list_documents", "kb_query", "kb_upload_document"}


@pytest.fixture
def tweak_settings():
    """压 Settings（frozen dataclass）单项配置，用例结束自动还原（与 test_rate_limit_headers 同款）。"""
    from app.config import settings

    saved: dict[str, object] = {}

    def _set(name: str, value: object) -> None:
        if name not in saved:
            saved[name] = getattr(settings, name)
        object.__setattr__(settings, name, value)

    yield _set
    for name, old in saved.items():
        object.__setattr__(settings, name, old)


# ---------- 夹具与工具 ----------


@pytest.fixture
def mcp_factory(app_runtime):
    """SDK 客户端经 ASGI 传输直打真实 app（无外部进程）。"""
    app, _pool = app_runtime

    def factory(headers=None, timeout=None, auth=None):
        return httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://testserver",
            headers=headers or {},
            timeout=timeout,
            auth=auth,
        )

    return factory


def _open_session(mcp_factory, pat: str | None = None):
    """SDK 流式客户端 + ClientSession（async with 三层嵌套的复用点）。"""
    headers = {"Authorization": f"Bearer {pat}"} if pat else None
    return streamablehttp_client(_MCP_URL, headers=headers, httpx_client_factory=mcp_factory)


def _payload(res) -> object:
    """工具结果 → Python 对象：dict 返回 = 单 JSON 块；list 返回 = 逐项 JSON 块。"""
    texts = [c.text for c in res.content if getattr(c, "type", "") == "text"]
    if not texts:
        return None
    if len(texts) == 1:
        return json.loads(texts[0])
    return [json.loads(t) for t in texts]


def _error_code(res) -> str:
    """isError 结果的 code 字段（工具层业务错误契约）。"""
    assert res.isError, f"预期 isError=True，实际 {res.content}"
    body = _payload(res)
    assert isinstance(body, dict) and "code" in body, body
    return body["code"]


async def _new_user(client: httpx.AsyncClient, app_runtime=None) -> dict:
    """注册一个独立租户的新用户（隐式租户模式，天然与其他用户隔离）。

    app_runtime 传入时附带库内真实 tenant_id（限流窗口等清理要用）。
    """
    name = f"m_{uuid.uuid4().hex[:10]}"
    email = f"{name}@example.org"
    await request_email_code(client, email)
    r = await client.post(
        "/auth/register",
        json={"email": email, "code": TEST_CODE, "username": name, "password": "passw0rd123"},
    )
    assert r.status_code == 201, r.text
    out = {"headers": {"Authorization": f"Bearer {r.json()['access_token']}"}}
    if app_runtime is not None:
        _app, pool = app_runtime
        row = await pool.fetchrow(
            'SELECT id AS tenant_id FROM "user" WHERE email=$1', email
        )
        out["tenant_id"] = str(row["tenant_id"])
    return out


async def _mk_key(client: httpx.AsyncClient, headers: dict, name: str, scope: str) -> str:
    """生成 PAT，返回明文（仅此一次）。"""
    r = await client.post("/auth/api-keys", headers=headers, json={"name": name, "scope": scope})
    assert r.status_code == 201, r.text
    return r.json()["key"]


async def _new_kb(client: httpx.AsyncClient, headers: dict, name: str) -> str:
    r = await client.post("/kb", headers=headers, json={"name": name, "language": "en"})
    assert r.status_code == 201, r.text
    return r.json()["id"]


async def _call_initialize(client: httpx.AsyncClient, headers: dict | None = None):
    """裸 HTTP JSON-RPC initialize（curl 形态的等价断言通道）。"""
    body = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
        "protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "pytest", "version": "0"},
    }}
    return await client.post(_MCP_URL, json=body, headers=headers or {})


# ---------- 测试 1：握手 + stateless（连续两个独立无 session 头请求） ----------


async def test_initialize_handshake_and_stateless(client, app_runtime, owner, mcp_factory):
    """initialize 成功（serverInfo.name=kb-saas、instructions 非空、version 非空）；
    连续两个独立连接（无 Mcp-Session-Id 头）各自完成 initialize + tools/call。"""
    pat = await _mk_key(client, owner["headers"], "握手", scope="read_only")

    for round_no in (1, 2):
        async with _open_session(mcp_factory, pat) as (read, write, _):
            async with ClientSession(read, write) as s:
                init = await s.initialize()
                assert init.serverInfo.name == "kb-saas", init.serverInfo
                assert init.instructions, "instructions 不应为空"
                assert "kb_list_kbs" in init.instructions
                assert init.serverInfo.version, "serverInfo.version 不应为空"
                res = await s.call_tool("kb_list_kbs", {})
                assert not res.isError, res.content
                payload = _payload(res)
                assert isinstance(payload, dict) and "kbs" in payload, payload


# ---------- 测试 2：tools/list 契约（恰好 4 工具 / 描述 / schema / 注解） ----------


async def test_tools_list_contract(client, owner, mcp_factory):
    """恰好 4 个工具；每个 description ≥20 字符；inputSchema 全类型化（required 齐全）；
    annotations 断言（kb_query untrustedContentHint=true、kb_upload_document readOnlyHint=false）。"""
    pat = await _mk_key(client, owner["headers"], "契约", scope="read_only")
    async with _open_session(mcp_factory, pat) as (read, write, _):
        async with ClientSession(read, write) as s:
            await s.initialize()
            tools = await s.list_tools()

            names = {t.name for t in tools.tools}
            assert names == _EXPECTED_TOOLS, names  # 恰好 4 个（含删除零暴露回归）

            by_name = {t.name: t for t in tools.tools}
            for t in tools.tools:
                assert t.description and len(t.description) >= 20, t.name
                assert t.inputSchema.get("type") == "object", t.name

            kb_docs = by_name["kb_list_documents"]
            props = kb_docs.inputSchema["properties"]
            assert props["kb_id"]["type"] == "string"
            assert set(kb_docs.inputSchema.get("required", [])) == {"kb_id"}

            kb_query = by_name["kb_query"]
            props = kb_query.inputSchema["properties"]
            assert props["kb_id"]["type"] == "string" and props["query"]["type"] == "string"
            assert set(kb_query.inputSchema.get("required", [])) == {"kb_id", "query"}
            # 可选续话令牌（Stage 7 决策）：类型化 + 描述，不进 required
            conv = props["conversation_id"]
            assert conv.get("type") == "string" or "string" in str(conv.get("anyOf", "")), conv
            assert "续话令牌" in conv.get("description", ""), conv

            upload = by_name["kb_upload_document"]
            props = upload.inputSchema["properties"]
            assert props["kb_id"]["type"] == "string"
            assert props["filename"]["type"] == "string"
            assert props["content_base64"]["type"] == "string"
            # 可选参数也必须类型化：Optional[str] 生成 anyOf([string, null])
            ct = props["content_type"]
            assert ct.get("type") == "string" or "string" in str(ct.get("anyOf", "")), ct
            assert set(upload.inputSchema.get("required", [])) == {"kb_id", "filename", "content_base64"}
            # D6：工具描述必须含"消耗入库额度"
            assert "消耗入库额度" in upload.description

            assert by_name["kb_list_kbs"].annotations.readOnlyHint is True
            assert by_name["kb_list_documents"].annotations.readOnlyHint is True
            assert by_name["kb_query"].annotations.readOnlyHint is True
            assert by_name["kb_query"].annotations.untrustedContentHint is True
            assert by_name["kb_upload_document"].annotations.readOnlyHint is False


# ---------- 测试 3：HTTP 层 401（无/垃圾/已吊销） ----------


async def test_http_401_challenge(client, app_runtime, owner):
    """无 Authorization / 非 Bearer / 非 kb_ 前缀 / 未知 PAT / 已吊销 PAT → 401 +
    WWW-Authenticate: Bearer + 统一 JSON（401 只发生在 HTTP 层，不进工具层）。"""
    _app, pool = app_runtime

    async def expect_401(headers: dict | None):
        r = await _call_initialize(client, headers)
        assert r.status_code == 401, (headers, r.status_code, r.text)
        assert r.headers.get("www-authenticate") == "Bearer", r.headers
        body = r.json()
        assert body["code"] == "UNAUTHORIZED" and body.get("requestId"), body

    await expect_401(None)                       # 无 Authorization
    await expect_401({"Authorization": "Bearer notkb_" + "x" * 40})   # 非 kb_ 前缀（JWT/垃圾串）
    await expect_401({"Authorization": "Basic abcdef"})               # 非 Bearer
    await expect_401({"Authorization": "Bearer kb_" + "x" * 43})      # 未知 PAT
    await expect_401({"Authorization": "Bearer"})                     # 空 token

    # 已吊销 PAT → 401（吊销即时生效契约）
    pat = await _mk_key(client, owner["headers"], "待吊销", scope="read_only")
    key_id = next(
        x["id"] for x in (await client.get("/auth/api-keys", headers=owner["headers"])).json()
        if x["prefix"] == pat[:12]
    )
    r = await client.delete(f"/auth/api-keys/{key_id}", headers=owner["headers"])
    assert r.status_code == 204
    await expect_401({"Authorization": f"Bearer {pat}"})


# ---------- 测试 4：scope 贯通（只读 PAT 上传 403 INSUFFICIENT_SCOPE / 读写 PAT 成功） ----------


async def test_scope_enforced_on_upload(client, app_runtime, owner, mcp_factory):
    """只读 PAT 调 kb_upload_document → 工具错误 code=INSUFFICIENT_SCOPE（不烧配额）；
    读写 PAT → 上传成功（scope 贯通到工具层）。"""
    _app, pool = app_runtime
    H = owner["headers"]
    kb_id = await _new_kb(client, H, "MCP 上传库")
    content = base64.b64encode("MCP 上传的文档内容".encode()).decode()

    read_only = await _mk_key(client, H, "只读", scope="read_only")
    async with _open_session(mcp_factory, read_only) as (read, write, _):
        async with ClientSession(read, write) as s:
            await s.initialize()
            res = await s.call_tool(
                "kb_upload_document",
                {"kb_id": kb_id, "filename": "mcp_ro.txt", "content_base64": content},
            )
            assert _error_code(res) == "INSUFFICIENT_SCOPE"
            body = _payload(res)
            assert set(body) == {"code", "message", "requestId"}, body
            # scope 拒绝不烧配额
            n = await pool.fetchval(
                "SELECT COALESCE(SUM(count),0) FROM usage_counter WHERE tenant_id=$1 AND kind='upload'",
                owner["tenant_id"],
            )
            assert n == 0

    read_write = await _mk_key(client, H, "读写", scope="read_write")
    async with _open_session(mcp_factory, read_write) as (read, write, _):
        async with ClientSession(read, write) as s:
            await s.initialize()
            res = await s.call_tool(
                "kb_upload_document",
                {"kb_id": kb_id, "filename": "mcp_rw.txt", "content_base64": content,
                 "content_type": "text/plain"},
            )
            assert not res.isError, res.content
            payload = _payload(res)
            assert payload["status"] in ("pending", "processing", "processed"), payload
            assert payload["file_path"] == "mcp_rw.txt"
            assert payload["duplicate"] is False
            # 配额已消耗（与 REST 同一账本）
            n = await pool.fetchval(
                "SELECT COALESCE(SUM(count),0) FROM usage_counter WHERE tenant_id=$1 AND kind='upload'",
                owner["tenant_id"],
            )
            assert n == 1

    # 工具层与 REST 共用 kb：REST 文档列表可见 MCP 上传的文档
    r = await client.get(f"/kb/{kb_id}/documents", headers=H)
    assert r.status_code == 200
    assert {"mcp_ro.txt", "mcp_rw.txt"} <= {d["file_path"] for d in r.json()} or any(
        d["file_path"] == "mcp_rw.txt" for d in r.json()
    )


# ---------- 测试 5：kb_query 非流式聚合 + 落库与 REST 互通 ----------


async def test_kb_query_aggregation_and_rest_interop(client, app_runtime, owner, mcp_factory, monkeypatch):
    """kb_query：非流式返回 answer 非空 + citations 结构存在 + conversation 落库
    （user/assistant 消息完整，与 REST 会话互通——REST 消息接口可见同一历史）。"""
    from app.services import query_service

    fake_citations = {
        "chunks": [{"chunk_id": "c1", "file_path": "seed.txt", "snippet": "片段"}],
        "entities": [], "relationships": [],
    }

    async def _fake_citations(registry, rag, workspace, query, history, opts):
        return fake_citations, None

    async def _fake_stream(registry, rag, workspace, query, param):
        for tok in ("MCP ", "聚合 ", "答案"):
            yield tok

    monkeypatch.setattr(query_service, "retrieve_citations", _fake_citations)
    monkeypatch.setattr(query_service, "stream_answer", _fake_stream)

    H = owner["headers"]
    kb_id = await _new_kb(client, H, "MCP 问答库")
    pat = await _mk_key(client, H, "问答", scope="read_only")

    async with _open_session(mcp_factory, pat) as (read, write, _):
        async with ClientSession(read, write) as s:
            await s.initialize()
            res = await s.call_tool("kb_query", {"kb_id": kb_id, "query": "MCP 可以提问吗"})
            assert not res.isError, res.content
            payload = _payload(res)
            assert payload["answer"] == "MCP 聚合 答案", payload
            assert payload["citations"] == fake_citations
            assert payload["conversation_id"], "conversation_id 不应为空"

    # REST 互通：同 JWT 读该会话消息，user/assistant 完整落库（含 citations 快照）
    conv_id = payload["conversation_id"]
    r = await client.get(f"/kb/{kb_id}/sessions/{conv_id}/messages", headers=H)
    assert r.status_code == 200, r.text
    msgs = r.json()
    assert [m["role"] for m in msgs] == ["user", "assistant"]
    assert msgs[0]["content"] == "MCP 可以提问吗"
    assert msgs[1]["content"] == "MCP 聚合 答案"
    assert msgs[1]["citations"] == fake_citations


# ---------- 测试 5 续：kb_query 续话令牌 conversation_id（同会话多轮闭环） ----------


async def test_kb_query_conversation_continuation(client, app_runtime, owner, mcp_factory, monkeypatch):
    """带 conversation_id 连调两次 kb_query：两轮落同一 conversation、第二轮
    注入第一轮历史（续话闭环）；REST 消息接口可见完整两轮（与 REST 互通）。"""
    from app.services import query_service

    seen_histories: list[list[dict]] = []

    async def _fake_citations(registry, rag, workspace, query, history, opts):
        seen_histories.append([dict(m) for m in history])
        return None, None

    async def _fake_stream(registry, rag, workspace, query, param):
        yield "第一答" if query == "第一问" else "第二答"

    monkeypatch.setattr(query_service, "retrieve_citations", _fake_citations)
    monkeypatch.setattr(query_service, "stream_answer", _fake_stream)

    H = owner["headers"]
    kb_id = await _new_kb(client, H, "MCP 续话库")
    pat = await _mk_key(client, H, "续话", scope="read_only")

    async with _open_session(mcp_factory, pat) as (read, write, _):
        async with ClientSession(read, write) as s:
            await s.initialize()
            # 第一轮：不传 conversation_id → 新建会话（既有行为零变化）
            res1 = await s.call_tool("kb_query", {"kb_id": kb_id, "query": "第一问"})
            assert not res1.isError, res1.content
            p1 = _payload(res1)
            assert p1["answer"] == "第一答", p1
            cid = p1["conversation_id"]
            assert cid, "conversation_id 不应为空"

            # 第二轮：把返回的 conversation_id 原样传入 → 同一 conversation
            res2 = await s.call_tool(
                "kb_query", {"kb_id": kb_id, "query": "第二问", "conversation_id": cid}
            )
            assert not res2.isError, res2.content
            p2 = _payload(res2)
            assert p2["answer"] == "第二答", p2
            assert p2["conversation_id"] == cid, p2

    # 续话闭环：第一轮历史为空（新会话），第二轮已注入第一轮 user+assistant
    assert seen_histories[0] == [], seen_histories
    assert [m["role"] for m in seen_histories[1]] == ["user", "assistant"], seen_histories
    assert seen_histories[1][0]["content"] == "第一问"
    assert seen_histories[1][1]["content"] == "第一答"

    # REST 互通：同一 conversation 四条消息（两轮完整落库）
    r = await client.get(f"/kb/{kb_id}/sessions/{cid}/messages", headers=H)
    assert r.status_code == 200, r.text
    msgs = r.json()
    assert [m["role"] for m in msgs] == ["user", "assistant", "user", "assistant"]
    assert [m["content"] for m in msgs] == ["第一问", "第一答", "第二问", "第二答"]


# ---------- 测试 5 续：conversation_id 非法/越权（与 REST 会话 404 语义一致） ----------


async def test_kb_query_invalid_conversation_id(client, app_runtime, owner, mcp_factory, monkeypatch):
    """conversation_id 不存在/他人会话/格式非法 → 工具错误 code=NOT_FOUND
    （ensure_session 归属校验，语义同 REST 404；走 isError=true 不炸协议层）。"""
    from app.services import query_service

    async def _fake_citations(registry, rag, workspace, query, history, opts):
        return None, None

    async def _fake_stream(registry, rag, workspace, query, param):
        yield "ok"

    monkeypatch.setattr(query_service, "retrieve_citations", _fake_citations)
    monkeypatch.setattr(query_service, "stream_answer", _fake_stream)

    _app, pool = app_runtime
    H = owner["headers"]
    kb_id = await _new_kb(client, H, "续话校验库")
    pat = await _mk_key(client, H, "续话校验", scope="read_only")

    # 他人真实会话：独立用户注册 + 建库 + 直插 conversation_session（跨租户越权样本）
    name = f"m_{uuid.uuid4().hex[:10]}"
    email = f"{name}@example.org"
    await request_email_code(client, email)
    r = await client.post(
        "/auth/register",
        json={"email": email, "code": TEST_CODE, "username": name, "password": "passw0rd123"},
    )
    assert r.status_code == 201, r.text
    peer_headers = {"Authorization": f"Bearer {r.json()['access_token']}"}
    peer_kb = await _new_kb(client, peer_headers, "他人续话库")
    peer = await pool.fetchrow(
        'SELECT id AS user_id, tenant_id FROM "user" WHERE email=$1', email
    )
    foreign_conv = str(
        await pool.fetchval(
            "INSERT INTO conversation_session (tenant_id, user_id, kb_id) "
            "VALUES ($1, $2, $3) RETURNING id",
            peer["tenant_id"], peer["user_id"], uuid.UUID(peer_kb),
        )
    )

    async with _open_session(mcp_factory, pat) as (read, write, _):
        async with ClientSession(read, write) as s:
            await s.initialize()
            # 不存在的会话
            res = await s.call_tool(
                "kb_query",
                {"kb_id": kb_id, "query": "幽灵会话", "conversation_id": str(uuid.uuid4())},
            )
            assert _error_code(res) == "NOT_FOUND"
            # 他人会话（跨租户按不存在处理，不暴露存在性）
            res = await s.call_tool(
                "kb_query",
                {"kb_id": kb_id, "query": "越权会话", "conversation_id": foreign_conv},
            )
            assert _error_code(res) == "NOT_FOUND"
            # 格式非法（非 UUID 串按不存在处理，不让 asyncpg 报 500）
            res = await s.call_tool(
                "kb_query",
                {"kb_id": kb_id, "query": "垃圾串", "conversation_id": "not-a-uuid"},
            )
            assert _error_code(res) == "NOT_FOUND"
            body = _payload(res)
            assert set(body) == {"code", "message", "requestId"}, body


# ---------- 测试 6：限流贯通（per_minute 压到 1 → 第二次 RATE_LIMITED + retry_after） ----------


async def test_rate_limit_enforced_on_kb_query(client, app_runtime, owner, mcp_factory, monkeypatch, tweak_settings):
    """per_minute 压到 1 连调 kb_query → 第二次工具错误 code=RATE_LIMITED 且带 retry_after
    （限流与 REST 同源同账本：kind=query 的 PG 窗口表）。"""
    from app.services import query_service

    async def _fake_citations(registry, rag, workspace, query, history, opts):
        return None, None

    async def _fake_stream(registry, rag, workspace, query, param):
        yield "ok"

    monkeypatch.setattr(query_service, "retrieve_citations", _fake_citations)
    monkeypatch.setattr(query_service, "stream_answer", _fake_stream)

    _app, pool = app_runtime
    # 独立用户 = 独立租户 = 独立限流窗口，不与其他用例互相消耗
    user = await _new_user(client, app_runtime)
    kb_id = await _new_kb(client, user["headers"], "限流独立库")
    pat = await _mk_key(client, user["headers"], "限流", scope="read_only")
    tweak_settings("rate_limit_query_per_minute", 1)

    try:
        async with _open_session(mcp_factory, pat) as (read, write, _):
            async with ClientSession(read, write) as s:
                await s.initialize()
                res1 = await s.call_tool("kb_query", {"kb_id": kb_id, "query": "第一次"})
                assert not res1.isError, res1.content

                res2 = await s.call_tool("kb_query", {"kb_id": kb_id, "query": "第二次"})
                assert _error_code(res2) == "RATE_LIMITED"
                body = _payload(res2)
                assert set(body) == {"code", "message", "requestId", "retry_after"}, body
                assert isinstance(body["retry_after"], int) and 1 <= body["retry_after"] <= 60
    finally:
        await pool.execute("DELETE FROM rate_limit_window WHERE tenant_id=$1", user["tenant_id"])


# ---------- 测试 7：越权（PAT A 调 B 的 kb → NOT_FOUND / FORBIDDEN） ----------


async def test_cross_tenant_forbidden(client, owner, mcp_factory):
    """PAT A 调 B 的 kb_id → 工具错误 FORBIDDEN；不存在的 kb_id → NOT_FOUND（语义同 REST）。"""
    kb_id = await _new_kb(client, owner["headers"], "隔离库")
    peer = await _new_user(client)
    pat = await _mk_key(client, peer["headers"], "越权", scope="read_write")

    async with _open_session(mcp_factory, pat) as (read, write, _):
        async with ClientSession(read, write) as s:
            await s.initialize()
            # 他人 kb：FORBIDDEN（越权不回 404 的 Stage 2 决策在工具层延续）
            res = await s.call_tool("kb_list_documents", {"kb_id": kb_id})
            assert _error_code(res) == "FORBIDDEN"

            # 不存在的 kb：NOT_FOUND
            res = await s.call_tool("kb_list_documents", {"kb_id": str(uuid.uuid4())})
            assert _error_code(res) == "NOT_FOUND"


# ---------- 测试 8：删除工具零暴露（D6 双保险回归锁） ----------


async def test_no_delete_tools_exposed(client, owner, mcp_factory):
    """tools/list 恰好 4 个工具、名称不含 delete/remove（蓝本删除零暴露断言位）。"""
    pat = await _mk_key(client, owner["headers"], "零暴露", scope="read_only")
    async with _open_session(mcp_factory, pat) as (read, write, _):
        async with ClientSession(read, write) as s:
            init = await s.initialize()
            tools = await s.list_tools()
            names = {t.name for t in tools.tools}
            assert names == _EXPECTED_TOOLS
            assert not any("delete" in n.lower() or "remove" in n.lower() for n in names), names
            # instructions 明示"有意不提供"
            assert "不提供任何删除类工具" in init.instructions
