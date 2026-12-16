"""MVP6 Stage 3（PAT 鉴权）集成测试：scope 贯通为主轴（蓝本测试计划 10 条）。

成本控制：查询类 200 的验证用 monkeypatch 短路引擎生成段（鉴权发生在
query_kb 入口依赖处，403/401 在生成之前就分流——放行语义与 LLM 无关）；
上传只验证接口 200（引擎异步处理，不轮询终态）。

测试 7（JWT 回归）由全量既有测试承担，本文件不重复。
"""

from __future__ import annotations

import hashlib
import uuid

import httpx

from tests.conftest import TEST_CODE, request_email_code


# ---------- 工具 ----------


async def _new_kb(client: httpx.AsyncClient, headers: dict, name: str) -> str:
    r = await client.post("/kb", headers=headers, json={"name": name, "language": "en"})
    assert r.status_code == 201, r.text
    return r.json()["id"]


async def _mk_key(client: httpx.AsyncClient, headers: dict, name: str, scope: str) -> dict:
    r = await client.post("/auth/api-keys", headers=headers, json={"name": name, "scope": scope})
    assert r.status_code == 201, r.text
    return r.json()


def _pat(value: str) -> dict:
    return {"Authorization": f"Bearer {value}"}


async def _new_user(client: httpx.AsyncClient) -> dict:
    """注册一个独立租户的新用户（隐式租户模式，天然与 owner 隔离）。"""
    name = f"p_{uuid.uuid4().hex[:10]}"
    email = f"{name}@example.org"
    await request_email_code(client, email)
    r = await client.post(
        "/auth/register",
        json={"email": email, "code": TEST_CODE, "username": name, "password": "passw0rd123"},
    )
    assert r.status_code == 201, r.text
    return {"headers": {"Authorization": f"Bearer {r.json()['access_token']}"}}


# ---------- 计划 1：生成与入参校验 ----------


async def test_generate_key_201_and_validation(client, owner):
    """201 带明文（kb_ 前缀）+ name/scope 正确；name 空白 400 / 超 50 字 422 / scope 非法 422。"""
    H = owner["headers"]
    k = await _mk_key(client, H, name="我的 Agent", scope="read_write")
    assert k["key"].startswith("kb_") and len(k["key"]) > 40
    assert k["name"] == "我的 Agent"
    assert k["scope"] == "read_write"
    assert k["prefix"] == k["key"][:12]
    assert "id" in k and "created_at" in k

    # name 空白（Pydantic min_length=1 放过空串外的纯空白）→ 业务 400
    r = await client.post("/auth/api-keys", headers=H, json={"name": "   ", "scope": "read_only"})
    assert r.status_code == 400, r.text
    assert r.json()["code"] == "BAD_REQUEST"

    # name 超 50 字 → 边界 422
    r = await client.post("/auth/api-keys", headers=H, json={"name": "长" * 51, "scope": "read_only"})
    assert r.status_code == 422

    # scope 非法 → Literal 422
    r = await client.post("/auth/api-keys", headers=H, json={"name": "x", "scope": "admin"})
    assert r.status_code == 422

    # 无凭证 → 401
    r = await client.post("/auth/api-keys", json={"name": "x", "scope": "read_only"})
    assert r.status_code == 401 and r.json()["code"] == "UNAUTHORIZED"


# ---------- 计划 2：明文唯一性（库中只有哈希；响应体不回明文） ----------


async def test_plain_key_only_in_generate_response(client, app_runtime, owner):
    """库中 key_hash = sha256(明文)；列表/再次查询均无明文与 key_hash 字段。"""
    _app, pool = app_runtime
    H = owner["headers"]
    k = await _mk_key(client, H, name="唯一性", scope="read_only")

    row = await pool.fetchrow("SELECT key_hash, prefix FROM api_key WHERE id = $1::uuid", k["id"])
    assert row is not None
    assert row["key_hash"] == hashlib.sha256(k["key"].encode("utf-8")).hexdigest()
    assert row["prefix"] == k["key"][:12]

    # 列表：无明文字段、无 key_hash
    r = await client.get("/auth/api-keys", headers=H)
    assert r.status_code == 200
    item = next(x for x in r.json() if x["id"] == k["id"])
    assert "key" not in item and "key_hash" not in item
    assert item["prefix"] == k["prefix"]
    assert item["scope"] == "read_only" and item["revoked_at"] is None


# ---------- 计划 3：读写 PAT 全链路可用 ----------


async def test_read_write_pat_full_chain(client, owner):
    """读写 PAT：列库 200 / 建库 201 / 上传 200（auth_scope=read_write 放行写端点）。"""
    H = owner["headers"]
    k = await _mk_key(client, H, name="读写链路", scope="read_write")
    P = _pat(k["key"])

    r = await client.get("/kb", headers=P)
    assert r.status_code == 200, r.text

    r = await client.post("/kb", headers=P, json={"name": "PAT 建的库", "language": "en"})
    assert r.status_code == 201, r.text
    kb_id = r.json()["id"]

    r = await client.post(
        f"/kb/{kb_id}/documents", headers=P,
        files={"file": ("pat_doc.txt", "PAT 上传的文档内容".encode(), "text/plain")},
    )
    assert r.status_code in (200, 201), r.text


# ---------- 计划 4：只读 PAT scope 贯通（核心） ----------


async def test_read_only_pat_scope_enforced(client, app_runtime, owner, monkeypatch):
    """只读 PAT：列库/列文档/列会话/查询 200；建库/上传/删库/删文档/改会话/删会话/建摘录 403
    且 code=INSUFFICIENT_SCOPE、details={scope, required}。"""
    _app, pool = app_runtime
    H = owner["headers"]
    kb_id = await _new_kb(client, H, "只读 PAT 库")

    # JWT 播种：一份文档 + 一个会话（供删文档/改删会话的 403 断言）
    r = await client.post(
        f"/kb/{kb_id}/documents", headers=H,
        files={"file": ("seed.txt", "播种文档".encode(), "text/plain")},
    )
    assert r.status_code in (200, 201), r.text
    doc_id = r.json()["id"]
    from app.repos import conversation_repo

    conv_id = str(
        await conversation_repo.ensure_session(
            pool, tenant_id=owner["tenant_id"], user_id=owner["user_id"],
            kb_id=kb_id, session_id=None,
        )
    )

    k = await _mk_key(client, H, name="只读", scope="read_only")
    P = _pat(k["key"])

    # 读类全 200
    assert (await client.get("/kb", headers=P)).status_code == 200
    assert (await client.get(f"/kb/{kb_id}/documents", headers=P)).status_code == 200
    assert (await client.get(f"/kb/{kb_id}/sessions", headers=P)).status_code == 200

    # 查询类 200：monkeypatch 短路检索与生成段（鉴权在入口依赖处已完成）
    from app.services import query_service

    async def _fake_citations(registry, rag, workspace, query, param):
        return None, param

    async def _fake_stream(registry, rag, workspace, query, param):
        yield "mock-token"

    monkeypatch.setattr(query_service, "retrieve_citations", _fake_citations)
    monkeypatch.setattr(query_service, "stream_answer", _fake_stream)
    r = await client.post(f"/kb/{kb_id}/query", headers=P, json={"query": "只读 PAT 可以提问"})
    assert r.status_code == 200, r.text

    # 写类全 403 INSUFFICIENT_SCOPE
    write_cases = [
        ("POST", "/kb", {"json": {"name": "越权建库", "language": "en"}}),
        ("POST", f"/kb/{kb_id}/documents",
         {"files": {"file": ("x.txt", b"x", "text/plain")}}),
        ("DELETE", f"/kb/{kb_id}", {}),
        ("DELETE", f"/kb/{kb_id}/documents/{doc_id}", {}),
        ("PATCH", f"/kb/{kb_id}/sessions/{conv_id}", {"json": {"title": "越权改名"}}),
        ("DELETE", f"/kb/{kb_id}/sessions/{conv_id}", {}),
        ("POST", f"/kb/{kb_id}/excerpts",
         {"json": {"messages": [{"session_id": conv_id, "msg_created_at": "2026-01-01T00:00:00Z", "seq": 0}]}}),
        # PAT 管理自身也是写端点（stage-7 review 安全修复）：只读 PAT 生成读写
        # Key = 一跳自我提权，吊销他人读写 Key = DoS，均须 403
        ("POST", "/auth/api-keys", {"json": {"name": "越权提权", "scope": "read_write"}}),
        ("DELETE", "/auth/api-keys/00000000-0000-0000-0000-000000000000", {}),
    ]
    for method, url, kw in write_cases:
        r = await client.request(method, url, headers=P, **kw)
        assert r.status_code == 403, f"{method} {url} 预期 403，实际 {r.status_code} {r.text[:200]}"
        body = r.json()
        assert body["code"] == "INSUFFICIENT_SCOPE", body
        assert body["details"] == {"scope": "read_only", "required": "read_write"}, body
        assert "read_only" in body["message"], body


# ---------- 计划 5：吊销语义 ----------


async def test_revoke_semantics(client, app_runtime, owner):
    """吊销后该 PAT 调任何端点 401；重复吊销 409；吊销他人 Key 404；未知 PAT 401。"""
    _app, pool = app_runtime
    H = owner["headers"]

    # 他人 Key：吊销他人/不存在 → 统一 404
    peer = await _new_user(client)
    other = await _mk_key(client, peer["headers"], name="别人的", scope="read_only")
    r = await client.delete(f"/auth/api-keys/{other['id']}", headers=H)
    assert r.status_code == 404, r.text
    ghost = str(uuid.uuid4())
    assert (await client.delete(f"/auth/api-keys/{ghost}", headers=H)).status_code == 404
    # 非法 UUID 按不存在处理（404 而非 500，Stage 7 review 修复回归锁）
    assert (await client.delete("/auth/api-keys/not-a-uuid", headers=H)).status_code == 404

    k = await _mk_key(client, H, name="待吊销", scope="read_only")
    P = _pat(k["key"])
    assert (await client.get("/kb", headers=P)).status_code == 200

    # 吊销 → 204；列表里 revoked_at 非空
    r = await client.delete(f"/auth/api-keys/{k['id']}", headers=H)
    assert r.status_code == 204, r.text
    item = next(x for x in (await client.get("/auth/api-keys", headers=H)).json() if x["id"] == k["id"])
    assert item["revoked_at"] is not None

    # 吊销后调任何端点 → 401（统一文案，不区分已吊销/未知）
    r = await client.get("/kb", headers=P)
    assert r.status_code == 401 and r.json()["code"] == "UNAUTHORIZED"
    r = await client.get("/auth/api-keys", headers=P)
    assert r.status_code == 401

    # 重复吊销 → 409
    r = await client.delete(f"/auth/api-keys/{k['id']}", headers=H)
    assert r.status_code == 409 and r.json()["code"] == "CONFLICT"

    # 完全未知的 kb_ 串 → 401
    assert (await client.get("/kb", headers=_pat("kb_" + "x" * 43))).status_code == 401


# ---------- 计划 6：PAT 用户隔离 ----------


async def test_pat_tenant_isolation(client, owner):
    """A 的 PAT 查 B 的 kb → 403（沿用 tenant_workspace 语义：越权不回 404）。"""
    kb_id = await _new_kb(client, owner["headers"], "隔离测试库")
    peer = await _new_user(client)
    k = await _mk_key(client, peer["headers"], name="隔离", scope="read_write")
    P = _pat(k["key"])

    r = await client.get(f"/kb/{kb_id}/documents", headers=P)
    assert r.status_code == 403, r.text
    assert r.json()["code"] == "FORBIDDEN"
    # peer 列库看不到 owner 的库
    ids = [x["id"] for x in (await client.get("/kb", headers=P)).json()]
    assert kb_id not in ids


# ---------- 计划 8：last_used_at 节流 ----------


async def test_last_used_at_throttled_60s(client, app_runtime, owner):
    """调用后字段更新；60s 内重复调用不重复写（行为可观测：时间戳不变）。"""
    _app, pool = app_runtime
    H = owner["headers"]
    k = await _mk_key(client, H, name="节流", scope="read_only")
    P = _pat(k["key"])

    row = await pool.fetchrow("SELECT last_used_at FROM api_key WHERE id = $1::uuid", k["id"])
    assert row["last_used_at"] is None

    await client.get("/kb", headers=P)
    first = await pool.fetchval("SELECT last_used_at FROM api_key WHERE id = $1::uuid", k["id"])
    assert first is not None

    # 60s 内重复调用：条件 UPDATE 不命中，时间戳保持不变
    await client.get("/kb", headers=P)
    second = await pool.fetchval("SELECT last_used_at FROM api_key WHERE id = $1::uuid", k["id"])
    assert second == first


# ---------- 计划 9：活跃 Key 上限 20 ----------


async def test_active_key_limit_20(client, app_runtime, owner):
    """第 21 把 409（播种 20 把活跃 key 后走接口生成）。"""
    _app, pool = app_runtime
    H = owner["headers"]
    from app.repos import api_key_repo

    for i in range(20):
        await api_key_repo.create(
            pool, user_id=owner["user_id"], name=f"seed-{i}", scope="read_only",
            key_hash=uuid.uuid4().hex, prefix=f"kb_seed{i:05d}",
        )
    r = await client.post("/auth/api-keys", headers=H, json={"name": "第 21 把", "scope": "read_only"})
    assert r.status_code == 409, r.text
    assert r.json()["code"] == "CONFLICT"
    assert "上限" in r.json()["message"]

    # 吊销一把后腾出名额 → 201
    rows = await pool.fetch(
        "SELECT id FROM api_key WHERE user_id = $1::uuid AND revoked_at IS NULL LIMIT 1",
        owner["user_id"],
    )
    r = await client.delete(f"/auth/api-keys/{rows[0]['id']}", headers=H)
    assert r.status_code == 204
    r = await client.post("/auth/api-keys", headers=H, json={"name": "补位", "scope": "read_only"})
    assert r.status_code == 201, r.text


# ---------- 计划 10：OpenAPI securitySchemes 含 patBearer（D9） ----------


async def test_openapi_declares_pat_bearer(client):
    r = await client.get("/openapi.json")
    assert r.status_code == 200
    schemes = r.json()["components"]["securitySchemes"]
    assert "patBearer" in schemes, schemes.keys()
    assert schemes["patBearer"]["scheme"] == "bearer"
    assert schemes["patBearer"]["type"] == "http"
    assert "kb_" in schemes["patBearer"]["description"]
