"""MVP6 Stage 2 回归：429 限流头族 + OpenAPI 错误 schema（ErrorEnvelope）。

构造方式沿用 conftest 的 app_runtime/client/owner 夹具；压限流配置用
tweak_settings（Settings 是 frozen dataclass，object.__setattr__ 受控改写，
用例结束自动还原）。

分钟窗口打满用「首次 404 消耗窗口计数」的 trick，不烧 LLM：enforce_rate_limit
是独立事务先提交，后续 404（会话不存在）不回滚它；同一窗口第二次请求即 429。
日配额沿用 test_flow 的写账本方式（直插 usage_counter）。
"""

from __future__ import annotations

import uuid

import httpx
import pytest

from app.config import settings

# httpx 响应头键一律小写
_RATE_LIMIT_HEADERS = (
    "retry-after",
    "ratelimit-limit",
    "ratelimit-remaining",
    "ratelimit-reset",
)


@pytest.fixture
def tweak_settings():
    """压 Settings（frozen dataclass）单项配置，用例结束自动还原。"""
    saved: dict[str, object] = {}

    def _set(name: str, value: object) -> None:
        if name not in saved:
            saved[name] = getattr(settings, name)
        object.__setattr__(settings, name, value)

    yield _set
    for name, old in saved.items():
        object.__setattr__(settings, name, old)


async def _new_kb(client: httpx.AsyncClient, headers: dict, name: str) -> str:
    r = await client.post("/kb", headers=headers, json={"name": name, "language": "en"})
    assert r.status_code == 201, r.text
    return r.json()["id"]


def _assert_no_rate_limit_headers(r: httpx.Response) -> None:
    for h in _RATE_LIMIT_HEADERS:
        assert h not in r.headers, f"非 429 响应不应出现限流头 {h}"


# ---------- 测试 1 + 3 + 5：分钟窗口四头 / body 结构回归 / 回滚语义 ----------


async def test_minute_window_429_headers(client, app_runtime, owner, tweak_settings):
    """分钟窗口压到 1：第一次 404 消耗窗口计数，第二次 429 带完整头族。

    同时锁 body 结构回归（仍是 {code, message, requestId}）与回滚语义
    （被拒请求的自增随事务撤销，窗口 count 不被 429 消耗）。
    """
    _app, pool = app_runtime
    tweak_settings("rate_limit_query_per_minute", 1)
    H = owner["headers"]
    kb_id = await _new_kb(client, H, "限流头测试库")
    try:
        # 第一次：enforce 计数 +1（独立事务已提交）→ 会话不存在 404（不烧 LLM）
        ghost = "ghost_" + uuid.uuid4().hex[:20]
        r404 = await client.post(
            f"/kb/{kb_id}/query", headers=H,
            json={"query": "第一次消耗窗口计数", "session_id": ghost},
        )
        assert r404.status_code == 404
        _assert_no_rate_limit_headers(r404)

        # 第二次：同窗口第 2 次 → 429 + 四头
        r = await client.post(f"/kb/{kb_id}/query", headers=H, json={"query": "第二次触发限流"})
        assert r.status_code == 429, r.text

        retry_after = int(r.headers["retry-after"])
        assert 1 <= retry_after <= 60, f"Retry-After 应为 1~60 整数，实际 {retry_after}"
        assert r.headers["ratelimit-limit"] == "1"
        assert r.headers["ratelimit-remaining"] == "0"
        # RateLimit-Reset 默认等于 Retry-After（客户端任选其一等待）
        assert int(r.headers["ratelimit-reset"]) == retry_after

        # body 结构回归：不新增字段、code 仍是 RATE_LIMITED
        body = r.json()
        assert set(body) == {"code", "message", "requestId"}
        assert body["code"] == "RATE_LIMITED"

        # 回滚语义：429 那次的自增已随事务撤销，窗口 count 仍为第一次的 1
        n = await pool.fetchval(
            "SELECT count FROM rate_limit_window WHERE tenant_id=$1 AND kind='query'",
            owner["tenant_id"],
        )
        assert n == 1, f"被拒请求不应消耗计数，实际 count={n}"
    finally:
        await pool.execute(
            "DELETE FROM rate_limit_window WHERE tenant_id=$1", owner["tenant_id"]
        )
        assert (await client.delete(f"/kb/{kb_id}", headers=H)).status_code == 204


# ---------- 测试 2：日配额 Retry-After ----------


async def test_daily_quota_429_headers(client, app_runtime, owner, tweak_settings):
    """日配额压到 1：账本直插 1 次 → 请求超限 429，Retry-After 为距次日 0 点秒数。"""
    _app, pool = app_runtime
    tweak_settings("quota_query_per_day", 1)
    H = owner["headers"]
    kb_id = await _new_kb(client, H, "日配额头测试库")
    try:
        await pool.execute(
            "INSERT INTO usage_counter (tenant_id, day, kind, user_id, count) "
            "VALUES ($1, CURRENT_DATE, 'query', $2, 1)",
            owner["tenant_id"], owner["user_id"],
        )
        r = await client.post(f"/kb/{kb_id}/query", headers=H, json={"query": "测试日配额上限"})
        assert r.status_code == 429, r.text

        retry_after = int(r.headers["retry-after"])
        assert 1 <= retry_after <= 86400, f"距次日 0 点秒数应 ≤ 86400，实际 {retry_after}"
        assert r.headers["ratelimit-limit"] == "1"
        assert r.headers["ratelimit-remaining"] == "0"
        assert int(r.headers["ratelimit-reset"]) == retry_after

        body = r.json()
        assert set(body) == {"code", "message", "requestId"}
        assert body["code"] == "RATE_LIMITED"
    finally:
        await pool.execute(
            "DELETE FROM usage_counter WHERE tenant_id=$1", owner["tenant_id"]
        )
        await pool.execute(
            "DELETE FROM rate_limit_window WHERE tenant_id=$1", owner["tenant_id"]
        )
        assert (await client.delete(f"/kb/{kb_id}", headers=H)).status_code == 204


# ---------- 测试 4：非 429 绝不带限流头 ----------


async def test_non_429_has_no_rate_limit_headers(client, owner):
    """401 / 404 响应绝不出现 Retry-After / RateLimit-*（语义污染防线）。"""
    # 401：无令牌
    r = await client.get("/auth/me")
    assert r.status_code == 401
    _assert_no_rate_limit_headers(r)

    # 404：知识库不存在（tenant_workspace 依赖层 404）
    r = await client.post(
        f"/kb/{uuid.uuid4()}/query", headers=owner["headers"], json={"query": "x"}
    )
    assert r.status_code == 404
    _assert_no_rate_limit_headers(r)

    # 422：入参校验失败
    r = await client.post(
        f"/kb/{uuid.uuid4()}/query", headers=owner["headers"], json={"query": ""}
    )
    assert r.status_code in (404, 422)
    _assert_no_rate_limit_headers(r)


# ---------- 测试 6：/openapi.json 引用 ErrorEnvelope ----------


async def test_openapi_429_422_reference_error_envelope(client):
    """/openapi.json：query/documents 端点的 429 与 422 响应 $ref ErrorEnvelope。"""
    r = await client.get("/openapi.json")
    assert r.status_code == 200
    spec = r.json()

    envelope_ref = "#/components/schemas/ErrorEnvelope"
    query_post = spec["paths"]["/kb/{kb_id}/query"]["post"]["responses"]
    assert query_post["429"]["content"]["application/json"]["schema"]["$ref"] == envelope_ref
    assert query_post["422"]["content"]["application/json"]["schema"]["$ref"] == envelope_ref

    upload_post = spec["paths"]["/kb/{kb_id}/documents"]["post"]["responses"]
    assert upload_post["429"]["content"]["application/json"]["schema"]["$ref"] == envelope_ref

    # schema 本体存在
    assert "ErrorEnvelope" in spec["components"]["schemas"]


# ---------- 测试 7：ErrorEnvelope 字段名与实际响应体逐一对照 ----------


async def test_error_envelope_matches_actual_body(client):
    """防 schema 与实现漂移：ErrorEnvelope properties/required 与真实错误响应对照。"""
    r = await client.get("/openapi.json")
    spec = r.json()
    envelope = spec["components"]["schemas"]["ErrorEnvelope"]
    schema_keys = set(envelope["properties"])
    assert schema_keys == {"code", "message", "requestId", "details"}
    assert set(envelope.get("required", [])) == {"code", "message", "requestId"}

    # 422 实际响应带 details：字段与 schema 逐一对应（name 别名问题在此暴露）
    r422 = await client.post("/auth/register", json={})
    assert r422.status_code == 422
    body = r422.json()
    assert set(body) == schema_keys
    assert body["code"] == "VALIDATION_ERROR"
    assert isinstance(body["details"], list) and body["details"]

    # 429 实际响应的键集（空 details 不出现）= schema required，
    # 真实 429 的精确断言在 test_minute_window_429_headers 中已锁。
    assert {"code", "message", "requestId"} == set(envelope.get("required", []))
