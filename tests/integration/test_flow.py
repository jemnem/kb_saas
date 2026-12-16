"""闭环集成测试：真 PG + 真引擎 + 真 LLM，锁住 Stage 4/5 全部关键闭环。

成本说明：引擎入库/查询真实调 LLM（单文档约 7-10s），整文件约 1-2 分钟。
测的是"协作行为正确"，断言备注解释为什么测它。

召回冒烟说明：断言回答包含文档特有词——验证的是"检索链路通 + 中文语言
一致性"，不是召回质量；质量评估（命中率/排序）属 RAG 评测体系，见
docs/MVP1待解决问题.md，不塞进 pytest。
"""

from __future__ import annotations

import asyncio
import uuid

import httpx

from tests.conftest import make_pdf

PASSWORD = "passw0rd123"
# 中文文档特有词：不存在于任何模型常识，回答里出现 = 检索链路真实命中
ZH_DOC = "真空零点能炼金术是本文虚构的核心技术，其关键装置为卡西米尔 extract 聚能环。"
ZH_KEYWORDS = ("真空零点能", "卡西米尔")
EN_DOC = "kb-saas e2e document about graph retrieval"


async def _register(client: httpx.AsyncClient) -> dict:
    from tests.conftest import TEST_CODE, request_email_code

    name = f"i_{uuid.uuid4().hex[:10]}"
    email = f"{name}@example.org"
    await request_email_code(client, email)
    r = await client.post(
        "/auth/register",
        json={"email": email, "code": TEST_CODE, "username": name, "password": PASSWORD},
    )
    assert r.status_code == 201, r.text
    return {"headers": {"Authorization": f"Bearer {r.json()['access_token']}"}, "tokens": r.json()}


async def _new_kb(client: httpx.AsyncClient, headers: dict, name: str) -> str:
    r = await client.post("/kb", headers=headers, json={"name": name, "language": "en"})
    assert r.status_code == 201, r.text
    return r.json()["id"]


async def _upload(client, headers, kb_id: str, filename: str, data: bytes) -> dict:
    r = await client.post(
        f"/kb/{kb_id}/documents", headers=headers,
        files={"file": (filename, data, "application/octet-stream")},
    )
    assert r.status_code in (200, 201), r.text
    return r.json()


async def _poll_processed(client, headers, kb_id: str, doc_id: str, timeout_s: float = 240) -> str:
    """轮询到终态。集成测试只接受 processed（failed 应该让测试直接红）。"""
    for _ in range(int(timeout_s / 5)):
        r = await client.get(f"/kb/{kb_id}/documents/{doc_id}/status", headers=headers)
        st = r.json()["status"]
        if st in ("processed", "failed"):
            return st
        await asyncio.sleep(5)
    return "timeout"


async def _sse_query(client, headers, kb_id: str, query: str):
    """发查询收集 SSE 事件：返回 (session_id, 全文, done, status)。"""
    tokens, sid, done, ev = [], None, False, None
    async with client.stream(
        "POST", f"/kb/{kb_id}/query", headers=headers, json={"query": query}
    ) as resp:
        status = resp.status_code
        async for line in resp.aiter_lines():
            if line.startswith("event: "):
                ev = line[7:]
            elif line.startswith("data: "):
                import json

                d = json.loads(line[6:])
                if ev == "meta":
                    sid = d["session_id"]
                elif ev == "token":
                    tokens.append(d["content"])
                elif ev == "done":
                    done = True
    return sid, "".join(tokens), done, status


# ---------- Stage 4：认证闭环 ----------


async def test_auth_full_cycle(client, app_runtime):
    """注册 → 重名 409 → 错密码 401 → me → 刷新 → 刷新令牌重放 401。

    重放检测值得单独锁：刷新令牌泄漏后最危险的用法就是重放，必须全端下线。
    """
    _app, pool = app_runtime
    username = "auth_" + uuid.uuid4().hex[:10]
    email = f"{username}@example.org"
    from tests.conftest import TEST_CODE, request_email_code

    await request_email_code(client, email)
    r = await client.post(
        "/auth/register",
        json={"email": email, "code": TEST_CODE, "username": username, "password": PASSWORD},
    )
    assert r.status_code == 201, r.text
    tokens = r.json()
    H = {"Authorization": f"Bearer {tokens['access_token']}"}

    # 重放已消费的验证码 → 400（已注册邮箱防枚举拿不到新码，409 只在并发
    # 注册竞态出现，由 test_email_register.py 用抢先建用户的对手模拟覆盖）
    r = await client.post(
        "/auth/register",
        json={"email": email, "code": TEST_CODE, "username": username, "password": PASSWORD},
    )
    assert r.status_code == 400
    # 错密码 401（邮箱枚举双防御：不区分"无此邮箱/密码错"）
    r = await client.post("/auth/login", json={"email": email, "password": "wrong-pass"})
    assert r.status_code == 401
    # me：令牌换身份
    r = await client.get("/auth/me", headers=H)
    assert r.status_code == 200 and r.json()["username"] == username
    # 刷新 → 新令牌可用 → 旧 refresh 重放 401
    r = await client.post("/auth/refresh", json={"refresh_token": tokens["refresh_token"]})
    assert r.status_code == 200
    # Stage 7 起刷新令牌随 Set-Cookie 轮换；cookie jar 里存着最新令牌，
    # 不清掉会掩盖"重放旧 body 令牌"的重放检测场景
    client.cookies.delete("kb_refresh_token")
    r = await client.post("/auth/refresh", json={"refresh_token": tokens["refresh_token"]})
    assert r.status_code == 401


async def test_kb_rbac_and_tenant_isolation(client, app_runtime, owner):
    """RBAC：member 不可建库（403）；跨租户统一 403（不回 404，防状态码侧信道）。"""
    _app, pool = app_runtime
    kb_id = await _new_kb(client, owner["headers"], "隔离测试库")

    # role 实时回库查（current_user 每次读库）→ UPDATE 降级即刻生效
    await pool.execute('UPDATE "user" SET role=$1 WHERE id=$2', "member", owner["user_id"])
    r = await client.post("/kb", headers=owner["headers"], json={"name": "member 建库", "language": "en"})
    assert r.status_code == 403
    # 列表不受角色影响（读权限 member 有）
    r = await client.get("/kb", headers=owner["headers"])
    assert any(kb["id"] == kb_id for kb in r.json())

    # 其他租户用户访问 owner 的 kb → 403（不是 404）
    other = await _register(client)
    r = await client.get(f"/kb/{kb_id}/documents", headers=other["headers"])
    assert r.status_code == 403
    r = await client.post(f"/kb/{kb_id}/query", headers=other["headers"], json={"query": "你好，测试跨租户访问"})
    assert r.status_code == 403


# ---------- Stage 5：文档生命周期（中英双语） ----------


async def test_document_en_pdf_lifecycle(client, owner):
    """英文 PDF：doc_id=mdhash(文件名) → 幂等 → 轮询 processed → 删除 → 404。"""
    H = owner["headers"]
    kb_id = await _new_kb(client, H, "英文生命周期库")
    try:
        doc = await _upload(client, H, kb_id, "en_doc.pdf", make_pdf(EN_DOC))
        doc_id = doc["id"]
        assert doc["duplicate"] is False
        # 幂等：同名重传不再入库，返回现状
        again = await _upload(client, H, kb_id, "en_doc.pdf", make_pdf(EN_DOC))
        assert again["duplicate"] is True and again["id"] == doc_id
        # 状态推到 processed（引擎真调 LLM 抽取）
        assert await _poll_processed(client, H, kb_id, doc_id) == "processed"
        # 删除 → 列表空 → 状态/删除 404
        assert (await client.delete(f"/kb/{kb_id}/documents/{doc_id}", headers=H)).status_code == 204
        assert (await client.get(f"/kb/{kb_id}/documents", headers=H)).json() == []
        assert (await client.get(f"/kb/{kb_id}/documents/{doc_id}/status", headers=H)).status_code == 404
    finally:
        assert (await client.delete(f"/kb/{kb_id}", headers=H)).status_code == 204


async def test_document_zh_txt_lifecycle_with_recall(client, app_runtime, owner):
    """中文 txt：入库 → 中文提问 → 回答含文档特有词（召回冒烟）→ 删 → 答不出。

    断言"含特有词"测的是链路通与语言一致（引擎存储/抽取为中文、bge-m3
    多语言向量、SSE 流完整），不是召回质量——质量评估属 RAG 评测体系。
    """
    _app, pool = app_runtime
    H = owner["headers"]
    kb_id = await _new_kb(client, H, "中文生命周期库")
    try:
        doc = await _upload(client, H, kb_id, "zh_doc.txt", ZH_DOC.encode())
        assert await _poll_processed(client, H, kb_id, doc["id"]) == "processed"
        ws = (await pool.fetchrow("SELECT workspace FROM kb WHERE id=$1", uuid.UUID(kb_id)))["workspace"]

        sid, answer, done, status = await _sse_query(client, H, kb_id, "什么是真空零点能炼金术？")
        assert status == 200 and done and sid, "SSE 流不完整"
        assert any(k in answer for k in ZH_KEYWORDS), f"回答未命中文档内容: {answer[:150]}"

        # 删除后再问：两重一致性都锁死——
        # ① PG 引擎表必须清空（行数是事实源，见下方硬核断言）；
        # ② 同句重问（"什么是真空零点能炼金术？"与第一问完全相同）不得再
        #    命中删除前答案。曾发现引擎 query 答案缓存按问题文本做 key、
        #    删除文档不清它 → 删除后同句重问泄漏已删内容；服务层已修
        #    （doc_service.delete_document 成功分支清 workspace 的 query
        #    缓存），此处同句重问即该修复的回归锁。
        r = await client.delete(f"/kb/{kb_id}/documents/{doc['id']}", headers=H)
        assert r.status_code == 204
        for tbl in ("lightrag_doc_status", "lightrag_doc_chunks", "lightrag_vdb_chunks_baai_bge_m3_1024d"):
            n = await pool.fetchval(f"SELECT count(*) FROM {tbl} WHERE workspace=$1", ws)
            assert n == 0, f"删除后 {tbl} 残留 {n} 行"

        _, answer2, done2, _ = await _sse_query(client, H, kb_id, "什么是真空零点能炼金术？")
        assert done2 and not any(k in answer2 for k in ZH_KEYWORDS)
    finally:
        assert (await client.delete(f"/kb/{kb_id}", headers=H)).status_code == 204


# ---------- Stage 5：配额与限流 429 ----------


async def test_quota_and_rate_limit_429(client, app_runtime, owner):
    """超日配额 / 超分钟限流都必须 429（不是 500），且判定挡在 LLM 花费前。

    不真实打满请求（烧 LLM 预算）：直接往 PG 账本写满，验证判定逻辑——
    与真实打满等价（判定读的就是这张表），省时省钱。
    """
    _app, pool = app_runtime
    H = owner["headers"]
    kb_id = await _new_kb(client, H, "限流测试库")
    try:
        # 日配额打满 → 429
        await pool.execute(
            "INSERT INTO usage_counter (tenant_id, day, kind, user_id, count) "
            "VALUES ($1, CURRENT_DATE, 'query', $2, 999999)",
            owner["tenant_id"], owner["user_id"],
        )
        r = await client.post(f"/kb/{kb_id}/query", headers=H, json={"query": "测试配额上限"})
        assert r.status_code == 429, f"预期 429，实际 {r.status_code}"
        await pool.execute("DELETE FROM usage_counter WHERE tenant_id=$1", owner["tenant_id"])

        # 分钟限流打满 → 429。UPSERT：刚才那次 429 请求已被限流判定写入窗口行
        await pool.execute(
            "INSERT INTO rate_limit_window (tenant_id, kind, window_start, count) "
            "VALUES ($1, 'query', date_trunc('minute', now()), 999999) "
            "ON CONFLICT (tenant_id, kind, window_start) DO UPDATE SET count = 999999",
            owner["tenant_id"],
        )
        r = await client.post(f"/kb/{kb_id}/query", headers=H, json={"query": "测试限流上限"})
        assert r.status_code == 429
        await pool.execute("DELETE FROM rate_limit_window WHERE tenant_id=$1", owner["tenant_id"])

        # 清账后恢复 200（空库 fallback 流）——限流不误伤
        r = await client.post(f"/kb/{kb_id}/query", headers=H, json={"query": "恢复后正常一次"})
        assert r.status_code == 200
    finally:
        assert (await client.delete(f"/kb/{kb_id}", headers=H)).status_code == 204


# ---------- MVP7：KB 语言契约 ----------


async def test_kb_language_contract(client, owner):
    """language 必填（缺省/非法值 422，落库前拦截）；创建与列表回显 language。

    建库时强制显式选择是产品决策（D1）：无默认值，用户必须意识到自己在选
    抽取语言；建后不可改（D2）由「编辑接口不存在 language 字段」保证。
    """
    H = owner["headers"]
    r = await client.post("/kb", headers=H, json={"name": "缺语言库"})
    assert r.status_code == 422
    r = await client.post("/kb", headers=H, json={"name": "非法语言库", "language": "fr"})
    assert r.status_code == 422
    r = await client.post("/kb", headers=H, json={"name": "中文语言库", "language": "zh"})
    assert r.status_code == 201, r.text
    assert r.json()["language"] == "zh"
    items = (await client.get("/kb", headers=H)).json()
    assert all("language" in kb for kb in items)
    assert any(kb["language"] == "zh" for kb in items)
