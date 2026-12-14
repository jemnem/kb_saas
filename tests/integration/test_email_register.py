"""邮箱验证码注册链路集成测试（MVP4 Stage 2）。

约定：
- 不真发信：monkeypatch email_sender.send_email 捕获邮件；验证码用
  monkeypatch generate_code 固定值（顺带覆盖前导零场景），绝不解析邮件正文。
- 不烧 LLM：本文件只碰认证接口。
- 60s 重发间隔不真睡：第二次请求紧跟第一次，天然落在窗口内。
- 每个测试先清验证码/IP 窗口表：IP 限频与每日上限是跨测试共享状态，
  不清会互相污染计数。
"""

from __future__ import annotations

import uuid

import pytest
import pytest_asyncio

from app import email_sender
from app.auth.jwt import hash_refresh_token
from app.services import email_code_service

# conftest autouse 桩会在 fixture 阶段覆盖 _enforce_ip_limit；
# 模块导入期留存真实现，IP 限频专用用例恢复使用
_REAL_IP_LIMIT = email_code_service._enforce_ip_limit


@pytest_asyncio.fixture(autouse=True)
async def _clean_email_tables(app_runtime):
    """清空验证码与 IP 窗口表：限频计数不能跨测试累积。"""
    _app, pool = app_runtime
    await pool.execute("DELETE FROM email_verification")
    await pool.execute("DELETE FROM email_code_ip_window")
    yield


@pytest.fixture
def fixed_code(monkeypatch) -> str:
    """固定验证码 042117：前导零场景顺手覆盖（%06d 与 6 位 pattern 双向校验）。"""
    monkeypatch.setattr(email_code_service, "generate_code", lambda: "042117")
    return "042117"


@pytest.fixture
def sent_emails(monkeypatch) -> list[dict]:
    """捕获发信参数（不真发）。"""
    box: list[dict] = []

    def fake_send(to: str, subject: str, body_html: str) -> None:
        box.append({"to": to, "subject": subject, "body": body_html})

    monkeypatch.setattr(email_sender, "send_email", fake_send)
    return box


def _email() -> str:
    return f"reg_{uuid.uuid4().hex[:10]}@example.org"


def _register_body(email: str, code: str) -> dict:
    return {
        "email": email,
        "code": code,
        "username": f"u_{uuid.uuid4().hex[:10]}",
        "password": "passw0rd123",
    }


async def _request_code(client, email: str):
    return await client.post("/auth/email/code", json={"email": email})


# ---------- 发码 ----------


async def test_send_code_happy(client, app_runtime, fixed_code, sent_emails):
    _app, pool = app_runtime
    email = _email()
    r = await _request_code(client, email)
    assert r.status_code == 200
    assert r.json()["message"] == email_code_service.MSG_CODE_SENT

    row = await pool.fetchrow(
        "SELECT code_hash, attempts, consumed_at FROM email_verification WHERE email = $1",
        email,
    )
    assert row is not None
    assert row["code_hash"] == hash_refresh_token(fixed_code)  # 落库是哈希
    assert row["code_hash"] != fixed_code
    assert row["attempts"] == 0 and row["consumed_at"] is None

    assert len(sent_emails) == 1
    assert sent_emails[0]["to"] == email
    assert fixed_code in sent_emails[0]["body"]  # 邮件正文含明文码


async def test_send_code_enumeration_defense(client, app_runtime, fixed_code, sent_emails):
    """已注册邮箱发码：统一 200 文案，不发信不插行。"""
    _app, pool = app_runtime
    email = _email()
    body = _register_body(email, fixed_code)
    assert (await _request_code(client, email)).status_code == 200
    r = await client.post("/auth/register", json=body)
    assert r.status_code == 201, r.text

    # 已注册后再发码
    sent_emails.clear()
    r = await _request_code(client, email)
    assert r.status_code == 200
    assert r.json()["message"] == email_code_service.MSG_CODE_SENT  # 同一句文案
    assert sent_emails == []  # 未发信
    rows = await pool.fetchval(
        "SELECT count(*) FROM email_verification WHERE email = $1 "
        "AND consumed_at IS NULL AND created_at > now() - interval '1 min'",
        email,
    )
    assert rows == 0  # 未插新码行


async def test_send_code_resend_interval(client, fixed_code, sent_emails):
    """60s 重发间隔：第二次请求立即跟发 → 429（不真睡）。"""
    email = _email()
    assert (await _request_code(client, email)).status_code == 200
    r = await _request_code(client, email)
    assert r.status_code == 429
    assert r.json()["message"] == email_code_service.MSG_RATE_LIMITED


async def test_send_code_daily_limit(client, app_runtime, fixed_code, sent_emails):
    """每邮箱每日 5 封上限：仓储直插 5 行（都算当日发送）后 → 429。"""
    _app, pool = app_runtime
    from app.repos import email_verification_repo as ev_repo

    email = _email()
    for _ in range(5):
        await ev_repo.insert_code(
            pool, email=email, code_hash="stub", purpose="register", ttl_minutes=10
        )
    r = await _request_code(client, email)
    assert r.status_code == 429


async def test_send_code_ip_limit(client, app_runtime, fixed_code, sent_emails, monkeypatch):
    """IP 每分钟 5 封：第 6 个不同邮箱 → 429。

    conftest 的 autouse 桩旁路了 IP 限频（全测试共用 testclient IP），
    这里恢复真实现并自带清窗口。
    """
    _app, pool = app_runtime
    monkeypatch.setattr(email_code_service, "_enforce_ip_limit", _REAL_IP_LIMIT)
    await pool.execute("DELETE FROM email_code_ip_window")
    for _ in range(5):
        r = await _request_code(client, _email())
        assert r.status_code == 200
    r = await _request_code(client, _email())
    assert r.status_code == 429


async def test_send_code_smtp_failure(client, app_runtime, fixed_code, monkeypatch):
    """SMTP 挂了 → 500 统一文案，不泄露底层错误。"""
    _app, pool = app_runtime

    def broken_send(to, subject, body_html):
        raise email_sender.EmailSendError("connection refused")

    monkeypatch.setattr(email_sender, "send_email", broken_send)
    email = _email()
    r = await _request_code(client, email)
    assert r.status_code == 500
    assert r.json()["message"] == email_code_service.MSG_SEND_FAILED
    assert "refused" not in r.text  # 底层错误不出响应


# ---------- 注册 ----------


async def test_register_happy_and_replay(client, app_runtime, fixed_code, sent_emails):
    """发码 → 注册 → 自动登录（令牌对）；消费过的码重放 → 400。"""
    _app, pool = app_runtime
    email = _email()
    assert (await _request_code(client, email)).status_code == 200

    r = await client.post("/auth/register", json=_register_body(email, fixed_code))
    assert r.status_code == 201, r.text
    data = r.json()
    assert data["access_token"] and data["refresh_token"]
    assert data["user"]["email"] == email

    row = await pool.fetchrow(
        'SELECT id FROM "user" WHERE email = $1', email
    )
    assert row is not None
    vr = await pool.fetchval(
        "SELECT consumed_at FROM email_verification WHERE email = $1", email
    )
    assert vr is not None  # 码已消费

    # 重放同一已消费码 → 无活跃码 → 400
    r = await client.post("/auth/register", json=_register_body(email, fixed_code))
    assert r.status_code == 400


async def test_register_wrong_code_five_times_burns_code(client, fixed_code, sent_emails):
    """错码 ×5 → 正确码也失效（防 6 位码爆破）。"""
    email = _email()
    assert (await _request_code(client, email)).status_code == 200
    for _ in range(5):
        r = await client.post("/auth/register", json=_register_body(email, "000000"))
        assert r.status_code == 400
    r = await client.post("/auth/register", json=_register_body(email, fixed_code))
    assert r.status_code == 400  # 满上限作废，正确码也进不去


async def test_register_expired_code(client, app_runtime, fixed_code, sent_emails):
    """超 10 分钟有效期 → 400（直改库代替真实等待）。"""
    _app, pool = app_runtime
    email = _email()
    assert (await _request_code(client, email)).status_code == 200
    await pool.execute(
        "UPDATE email_verification SET expires_at = now() - interval '1 min' "
        "WHERE email = $1",
        email,
    )
    r = await client.post("/auth/register", json=_register_body(email, fixed_code))
    assert r.status_code == 400


async def test_register_duplicate_email_conflict_keeps_code(
    client, app_runtime, fixed_code, sent_emails
):
    """并发注册兜底：唯一约束冲突 409，且事务回滚不烧码。"""
    _app, pool = app_runtime
    from app.repos import user_repo
    from app.security import password_hasher

    email = _email()
    assert (await _request_code(client, email)).status_code == 200
    # 模拟并发对手：直接抢先把用户建出来
    await user_repo.create_user_with_tenant(
        pool, email=email, username=f"u_{uuid.uuid4().hex[:10]}",
        password_hash=password_hasher.hash("passw0rd123"), tenant_name="抢先",
    )
    r = await client.post("/auth/register", json=_register_body(email, fixed_code))
    assert r.status_code == 409
    assert r.json()["message"] == "该邮箱已被注册"

    # 回滚后验证码仍活跃（没被白烧），换昵称可用同一码注册
    row = await pool.fetchrow(
        "SELECT consumed_at, attempts, expires_at FROM email_verification WHERE email = $1",
        email,
    )
    assert row["consumed_at"] is None and row["attempts"] == 0


async def test_register_code_format_validation(client):
    """code 非 6 位数字 → 422（pattern 边界）。"""
    email = _email()
    for bad in ("12345", "1234567", "12a456"):
        r = await client.post(
            "/auth/register", json=_register_body(email, bad)
        )
        assert r.status_code == 422, f"{bad} 应 422"


# ---------- 登录 ----------


async def test_login_email_and_dummy_hash_alignment(client, fixed_code, sent_emails):
    email = _email()
    assert (await _request_code(client, email)).status_code == 200
    body = _register_body(email, fixed_code)
    r = await client.post("/auth/register", json=body)
    assert r.status_code == 201

    # 邮箱 + 正确密码 → 200
    r = await client.post(
        "/auth/login", json={"email": email, "password": body["password"]}
    )
    assert r.status_code == 200
    assert r.json()["user"]["email"] == email

    # 大小写不敏感：大写邮箱登录（服务端统一 lower）→ 200
    r = await client.post(
        "/auth/login", json={"email": email.upper(), "password": body["password"]}
    )
    assert r.status_code == 200

    # 错密码 → 401 统一文案
    r = await client.post(
        "/auth/login", json={"email": email, "password": "wrong-pass-123"}
    )
    assert r.status_code == 401
    assert r.json()["message"] == "邮箱或密码错误"

    # 不存在的邮箱 → 401 同文案（dummy hash 时序对齐）
    r = await client.post(
        "/auth/login", json={"email": _email(), "password": body["password"]}
    )
    assert r.status_code == 401
    assert r.json()["message"] == "邮箱或密码错误"

    # 旧用户名当邮箱 → 422（EmailStr 格式拦截）
    r = await client.post(
        "/auth/login", json={"email": "not-an-email", "password": body["password"]}
    )
    assert r.status_code == 422
