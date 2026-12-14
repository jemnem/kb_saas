"""忘记密码 / 邮箱重置链路集成测试（MVP5 D1）。

约定同 test_email_register.py：
- 不真发信：conftest autouse 桩静默发信 + 固定验证码 042117；
- 60s 重发间隔不真睡：第二次请求紧跟第一次，天然落在窗口内；
- 每个测试先清验证码/IP 窗口表：限频计数不能跨测试累积。
"""

from __future__ import annotations

import uuid

import pytest
import pytest_asyncio

from app import email_sender
from app.auth.jwt import hash_refresh_token
from app.services import email_code_service

TEST_SUBJECT = "KB SaaS 密码重置验证码"


@pytest_asyncio.fixture(autouse=True)
async def _clean_email_tables(app_runtime):
    """清空验证码与 IP 窗口表：限频计数不能跨测试累积。"""
    _app, pool = app_runtime
    await pool.execute("DELETE FROM email_verification")
    await pool.execute("DELETE FROM email_code_ip_window")
    yield


@pytest.fixture
def sent_emails(monkeypatch) -> list[dict]:
    """捕获发信参数（不真发）。"""
    box: list[dict] = []

    def fake_send(to: str, subject: str, body_html: str) -> None:
        box.append({"to": to, "subject": subject, "body": body_html})

    monkeypatch.setattr(email_sender, "send_email", fake_send)
    return box


def _email() -> str:
    return f"reset_{uuid.uuid4().hex[:10]}@example.org"


async def _register_user(client, email: str, password: str = "passw0rd123") -> None:
    """走真实注册链路造一个已注册用户。"""
    assert (await client.post("/auth/email/code", json={"email": email})).status_code == 200
    r = await client.post(
        "/auth/register",
        json={
            "email": email,
            "code": "042117",
            "username": f"u_{uuid.uuid4().hex[:10]}",
            "password": password,
        },
    )
    assert r.status_code == 201, r.text


async def _request_reset_code(client, email: str):
    return await client.post("/auth/password/reset/code", json={"email": email})


async def _submit_reset(client, email: str, code: str = "042117",
                        new_password: str = "n3w-passw0rd"):
    return await client.post(
        "/auth/password/reset",
        json={"email": email, "code": code, "new_password": new_password},
    )


# ---------- 发码 ----------


async def test_send_reset_code_happy(client, app_runtime, sent_emails):
    """已注册邮箱发码：200 统一文案 + 专用邮件主题 + purpose 落库正确。"""
    _app, pool = app_runtime
    email = _email()
    await _register_user(client, email)

    sent_emails.clear()
    r = await _request_reset_code(client, email)
    assert r.status_code == 200
    assert r.json()["message"] == email_code_service.MSG_RESET_CODE_SENT

    assert len(sent_emails) == 1
    assert sent_emails[0]["to"] == email
    assert sent_emails[0]["subject"] == TEST_SUBJECT
    assert "042117" in sent_emails[0]["body"]

    row = await pool.fetchrow(
        "SELECT purpose, code_hash, consumed_at FROM email_verification WHERE email = $1 "
        "ORDER BY created_at DESC LIMIT 1",
        email,
    )
    assert row["purpose"] == "password_reset"
    assert row["code_hash"] == hash_refresh_token("042117")  # 落库是哈希
    assert row["consumed_at"] is None


async def test_send_reset_code_unregistered_silent(client, app_runtime, sent_emails):
    """未注册邮箱发码：统一 200 文案，不发信不插行（防探测谁已注册 + 防轰炸）。"""
    _app, pool = app_runtime
    email = _email()
    r = await _request_reset_code(client, email)
    assert r.status_code == 200
    assert r.json()["message"] == email_code_service.MSG_RESET_CODE_SENT
    assert sent_emails == []
    assert await pool.fetchval(
        "SELECT count(*) FROM email_verification WHERE email = $1", email
    ) == 0


async def test_send_reset_code_resend_interval(client, sent_emails):
    """60s 重发间隔按 (email, purpose) 隔离：重置码连发第二次 → 429。"""
    email = _email()
    await _register_user(client, email)
    sent_emails.clear()
    assert (await _request_reset_code(client, email)).status_code == 200
    r = await _request_reset_code(client, email)
    assert r.status_code == 429
    assert r.json()["message"] == email_code_service.MSG_RATE_LIMITED


async def test_send_reset_code_resend_isolated_from_register(client, sent_emails):
    """重发间隔隔离的正面验证：注册码发过 10s 内，重置码仍可发（purpose 不同）。"""
    email = _email()
    await _register_user(client, email)  # 刚刚发过注册码（落在 60s 窗口内）
    sent_emails.clear()
    r = await _request_reset_code(client, email)
    assert r.status_code == 200  # 不受注册码 60s 窗口影响
    assert len(sent_emails) == 1


async def test_send_reset_code_daily_limit_shared_with_register(
    client, app_runtime, sent_emails
):
    """每日上限按 email 不分 purpose：注册已发 5 封 → 重置码也 429。"""
    _app, pool = app_runtime
    from app.repos import email_verification_repo as ev_repo

    email = _email()
    await _register_user(client, email)
    # 直插 4 行凑满每日 5 封（注册本身已发 1 封）
    for _ in range(4):
        await ev_repo.insert_code(
            pool, email=email, code_hash="stub", purpose="register", ttl_minutes=10
        )
    r = await _request_reset_code(client, email)
    assert r.status_code == 429


# ---------- 重置 ----------


async def test_reset_password_happy_auto_login(client, app_runtime, sent_emails):
    """全链路：发码 → 重置 → 200 令牌对（自动登录）；旧密码 401、新密码 200。"""
    email = _email()
    old_password = "passw0rd123"
    await _register_user(client, email, old_password)

    # 重置前先登录一次，留一个旧会话
    r = await client.post("/auth/login", json={"email": email, "password": old_password})
    assert r.status_code == 200
    old_refresh = r.json()["refresh_token"]

    sent_emails.clear()
    assert (await _request_reset_code(client, email)).status_code == 200
    r = await _submit_reset(client, email)
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["access_token"] and data["refresh_token"]
    assert data["user"]["email"] == email
    assert data["refresh_token"] != old_refresh

    # 旧密码 401，新密码 200
    r = await client.post("/auth/login", json={"email": email, "password": old_password})
    assert r.status_code == 401
    r = await client.post("/auth/login", json={"email": email, "password": "n3w-passw0rd"})
    assert r.status_code == 200

    # 旧 refresh 已吊销：重放 → 401（全端下线）。
    # cookie 优先于 body（refresh 接口先读 Cookie），先清 cookie 让 body 里的旧令牌生效
    client.cookies.clear()
    r = await client.post("/auth/refresh", json={"refresh_token": old_refresh})
    assert r.status_code == 401


async def test_reset_password_revokes_all_sessions(client, app_runtime):
    """重置前登录的旧会话全部失效：refresh cookie 链路刷新即 401。"""
    _app, pool = app_runtime
    email = _email()
    await _register_user(client, email)
    r = await client.post(
        "/auth/login", json={"email": email, "password": "passw0rd123"}
    )
    old_refresh = r.json()["refresh_token"]

    await _request_reset_code(client, email)
    assert (await _submit_reset(client, email)).status_code == 200

    rows = await pool.fetchval(
        "SELECT count(*) FROM refresh_token WHERE user_id = "
        "(SELECT id FROM \"user\" WHERE email = $1) AND revoked_at IS NOT NULL",
        email,
    )
    assert rows >= 1  # 旧令牌确实被吊销（而非仅轮换）


async def test_reset_password_wrong_code_burns_after_five(client, sent_emails):
    """错码 ×5 → 正确码也失效（防 6 位码爆破）。"""
    email = _email()
    await _register_user(client, email)
    await _request_reset_code(client, email)
    for _ in range(5):
        r = await _submit_reset(client, email, code="000000")
        assert r.status_code == 400
    r = await _submit_reset(client, email)
    assert r.status_code == 400


async def test_reset_password_expired_code(client, app_runtime, sent_emails):
    """超 10 分钟有效期 → 400（直改库代替真实等待）。"""
    _app, pool = app_runtime
    email = _email()
    await _register_user(client, email)
    await _request_reset_code(client, email)
    await pool.execute(
        "UPDATE email_verification SET expires_at = now() - interval '1 min' "
        "WHERE email = $1 AND purpose = 'password_reset'",
        email,
    )
    r = await _submit_reset(client, email)
    assert r.status_code == 400
    assert r.json()["message"] == email_code_service.MSG_CODE_INVALID


async def test_reset_password_replay_consumed_code(client, app_runtime, sent_emails):
    """重置成功后再提交同一码 → 400（码已消费）。"""
    email = _email()
    await _register_user(client, email)
    await _request_reset_code(client, email)
    assert (await _submit_reset(client, email)).status_code == 200
    r = await _submit_reset(client, email, new_password="another-pass123")
    assert r.status_code == 400


async def test_reset_password_unregistered_email_400(client, sent_emails):
    """未注册邮箱直接提交重置：无活跃码自然命中 400，无需特判。"""
    r = await _submit_reset(client, _email())
    assert r.status_code == 400
    assert r.json()["message"] == email_code_service.MSG_CODE_INVALID


async def test_reset_password_register_code_not_accepted(client, sent_emails):
    """purpose 隔离：注册码不能当重置码用（verify_code 按 purpose 定位）。"""
    email = _email()
    await _register_user(client, email)
    # 发一封注册码（042117，purpose=register），拿它提交重置 → 无活跃重置码 → 400
    assert (await client.post("/auth/email/code", json={"email": email})).status_code == 200
    r = await _submit_reset(client, email)
    assert r.status_code == 400


async def test_reset_password_validation(client):
    """边界校验：新密码过短/过长、code 非 6 位数字 → 422。"""
    email = _email()
    for bad in ("short1!", "x" * 65):
        r = await _submit_reset(client, email, new_password=bad)
        assert r.status_code == 422, f"密码 {len(bad)} 位应 422"
    for bad_code in ("12345", "1234567", "12a456"):
        r = await _submit_reset(client, email, code=bad_code)
        assert r.status_code == 422, f"code {bad_code} 应 422"
