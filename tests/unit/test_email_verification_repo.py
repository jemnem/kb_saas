"""仓储层单测（MVP4 Stage 1）：验证码表行为 + email 登录数据通道。

跑真测试库（kb_saas_test，session 级重建自动应用 migration 011）：
验证码的生命周期规则（旧码作废/一次性/当日计数）是纯数据层事实，
mock 掉就等于没测。时间相关用直改库代替真实等待。
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
import pytest_asyncio

from app.auth.jwt import hash_refresh_token
from app.errors import ConflictError
from app.repos import email_verification_repo as ev_repo
from app.repos import user_repo
from app.security import password_hasher


@pytest_asyncio.fixture  # type: ignore[attr-defined]
async def pool(app_runtime):
    _app, pool = app_runtime
    return pool


def _email() -> str:
    return f"ev_{uuid.uuid4().hex[:10]}@example.org"


# ---------- email_verification_repo ----------


async def test_insert_and_get_active_code(pool):
    email = _email()
    row = await ev_repo.insert_code(
        pool, email=email, code_hash=hash_refresh_token("123456"),
        purpose="register", ttl_minutes=10,
    )
    assert row["email"] == email and row["attempts"] == 0
    assert row["consumed_at"] is None
    # 落库的是哈希，明文码不进表
    assert row["code_hash"] == hash_refresh_token("123456")
    assert row["code_hash"] != "123456"

    active = await ev_repo.get_active_code(pool, email, "register")
    assert active is not None and active["id"] == row["id"]
    # expires_at ≈ now + 10min（aware datetime，双向留 5s 容差——PG 容器时钟
    # 与宿主机存在毫秒级偏移，上界零余量断言会随机 flaky）
    assert row["expires_at"] - datetime.now(UTC) <= timedelta(minutes=10, seconds=5)
    assert row["expires_at"] > datetime.now(UTC) - timedelta(seconds=5)


async def test_insert_code_invalidates_previous(pool):
    email = _email()
    first = await ev_repo.insert_code(
        pool, email=email, code_hash=hash_refresh_token("111111"),
        purpose="register", ttl_minutes=10,
    )
    second = await ev_repo.insert_code(
        pool, email=email, code_hash=hash_refresh_token("222222"),
        purpose="register", ttl_minutes=10,
    )
    active = await ev_repo.get_active_code(pool, email, "register")
    assert active["id"] == second["id"]
    first_row = await pool.fetchrow(
        "SELECT consumed_at FROM email_verification WHERE id = $1", first["id"]
    )
    # 旧码已作废，即使还记得明文也换不回正确判定
    assert first_row["consumed_at"] is not None


async def test_get_active_code_purpose_and_missing(pool):
    email = _email()
    assert await ev_repo.get_active_code(pool, email, "register") is None
    await ev_repo.insert_code(
        pool, email=email, code_hash=hash_refresh_token("123456"),
        purpose="register", ttl_minutes=10,
    )
    # purpose 隔离：register 的码不服务 password_reset
    assert await ev_repo.get_active_code(pool, email, "password_reset") is None


async def test_expired_code_not_active(pool):
    email = _email()
    row = await ev_repo.insert_code(
        pool, email=email, code_hash=hash_refresh_token("123456"),
        purpose="register", ttl_minutes=10,
    )
    await pool.execute(
        "UPDATE email_verification SET expires_at = now() - interval '1 min' WHERE id = $1",
        row["id"],
    )
    assert await ev_repo.get_active_code(pool, email, "register") is None


async def test_attempts_consume_invalidate(pool):
    email = _email()
    row = await ev_repo.insert_code(
        pool, email=email, code_hash=hash_refresh_token("123456"),
        purpose="register", ttl_minutes=10,
    )
    assert await ev_repo.bump_attempts(pool, row["id"]) == 1
    assert await ev_repo.bump_attempts(pool, row["id"]) == 2
    fetched = await ev_repo.get_active_code(pool, email, "register")
    assert fetched["attempts"] == 2  # 错码不消费，码还活着

    await ev_repo.consume_code(pool, row["id"])
    assert await ev_repo.get_active_code(pool, email, "register") is None

    # 重放防线：消费过的码再 bump/查询都找不到活跃行
    row2 = await ev_repo.insert_code(
        pool, email=email, code_hash=hash_refresh_token("654321"),
        purpose="register", ttl_minutes=10,
    )
    await ev_repo.invalidate_code(pool, row2["id"])
    assert await ev_repo.get_active_code(pool, email, "register") is None


async def test_count_sent_today_and_latest_created_at(pool):
    email = _email()
    r1 = await ev_repo.insert_code(
        pool, email=email, code_hash=hash_refresh_token("111111"),
        purpose="register", ttl_minutes=10,
    )
    await ev_repo.insert_code(
        pool, email=email, code_hash=hash_refresh_token("222222"),
        purpose="register", ttl_minutes=10,
    )
    assert await ev_repo.count_sent_today(pool, email) == 2

    # 昨天的行不计入当日（直改库代替真实等待）
    await pool.execute(
        "UPDATE email_verification SET created_at = now() - interval '2 days' WHERE id = $1",
        r1["id"],
    )
    assert await ev_repo.count_sent_today(pool, email) == 1

    # 最近发码时间不看行状态：已作废行的 created_at 也算"发过"
    await ev_repo.invalidate_code(pool, r1["id"])
    latest = await ev_repo.get_latest_created_at(pool, email, "register")
    assert latest is not None and latest["created_at"] is not None


# ---------- user_repo：email 登录数据通道 ----------


async def test_create_user_with_email_and_login_lookup(pool):
    username = f"u_{uuid.uuid4().hex[:10]}"
    email = f"{username}@example.org"
    user = await user_repo.create_user_with_tenant(
        pool, email=email, username=username,
        password_hash=password_hasher.hash("passw0rd123"),
        tenant_name=f"{username}的默认空间",
    )
    assert user["email"] == email
    fetched = await user_repo.get_user_by_email(pool, email)
    assert fetched is not None and str(fetched["id"]) == str(user["id"])
    assert fetched["password_hash"]  # 登录要用哈希


async def test_duplicate_email_conflict(pool):
    email = _email()
    await user_repo.create_user_with_tenant(
        pool, email=email, username=f"u_{uuid.uuid4().hex[:10]}",
        password_hash=password_hasher.hash("passw0rd123"),
        tenant_name="t1",
    )
    with pytest.raises(ConflictError):
        await user_repo.create_user_with_tenant(
            pool, email=email, username=f"u_{uuid.uuid4().hex[:10]}",
            password_hash=password_hasher.hash("passw0rd123"),
            tenant_name="t2",
        )


async def test_email_unique_is_byte_exact(pool):
    # PG UNIQUE 是字节级精确匹配：大小写不同即两行——归一（lower）必须
    # 在写入边界（服务层/路由层）完成，仓储如实存取不做二次处理。
    email = _email()
    await user_repo.create_user_with_tenant(
        pool, email=email, username=f"u_{uuid.uuid4().hex[:10]}",
        password_hash=password_hasher.hash("passw0rd123"),
        tenant_name="t1",
    )
    upper_row = await user_repo.create_user_with_tenant(
        pool, email=email.upper(), username=f"u_{uuid.uuid4().hex[:10]}",
        password_hash=password_hasher.hash("passw0rd123"),
        tenant_name="t2",
    )
    assert upper_row["email"] == email.upper()
