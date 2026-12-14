"""邮箱验证码业务编排（MVP4 注册 / MVP5 密码重置）：发码 / 校验 / 事务。

规则：
- 防枚举三件套：发码统一文案、频控检查在防枚举判断之前（无论邮箱状态如何
  都消耗 IP 额度，堵"用频控响应探测频控边界"的侧信道）、登录 401 统一文案
  （在路由层，复用既有 dummy hash 时序对齐）。
- 注册与重置方向相反：注册「已注册不发码」，重置「未注册不发码」——各自
  静默返回统一文案，不泄露注册状态。
- 验证码只存 SHA-256 哈希（复用 hash_refresh_token 同款），比对用
  secrets.compare_digest 防时序侧信道；明文码只活在内存与邮件正文里，不进日志。
- 消费验证码与业务写入必须同一事务同一连接：中途失败回滚时码不被烧掉。
- 发信走 asyncio.to_thread：smtplib 是同步阻塞实现，直接 await 会卡事件循环。
"""

from __future__ import annotations

import asyncio
import secrets
from datetime import UTC, datetime

import asyncpg

from app import email_sender
from app.auth.jwt import hash_refresh_token
from app.config import settings
from app.errors import AppError, BadRequestError, ConflictError, RateLimitError
from app.logging import get_logger
from app.repos import email_verification_repo as ev_repo
from app.repos import user_repo
from app.security import password_hasher

logger = get_logger(__name__)

PURPOSE_REGISTER = "register"
PURPOSE_PASSWORD_RESET = "password_reset"

# 对外契约文案：一经发布不改（客户端做程序化判断靠 errors.code，文案只求稳定）
MSG_CODE_SENT = "若该邮箱可用，验证码已发送，请查收"
MSG_RESET_CODE_SENT = "若该邮箱已注册，重置验证码已发送，请查收"
MSG_CODE_INVALID = "验证码错误或已失效"
MSG_RATE_LIMITED = "发送过于频繁，请稍后再试"
MSG_SEND_FAILED = "邮件发送失败，请稍后重试"
MSG_RESET_SUCCESS = "密码已重置，已自动登录"


def generate_code() -> str:
    """6 位数字码：secrets 而非 random（码可换取账号），%06d 保前导零。"""
    return f"{secrets.randbelow(1_000_000):06d}"


def render_code_email(code: str, ttl_minutes: int, title: str = "KB SaaS 注册验证码",
                      intro: str = "请使用以下验证码完成注册：") -> str:
    """验证码邮件正文：简洁 HTML，大字号展示码 + 有效期 + 免责提示。"""
    return f"""\
<div style="font-family:-apple-system,'Segoe UI','PingFang SC',sans-serif;
            max-width:480px;margin:0 auto;padding:32px 24px;color:#1f2937;">
  <h2 style="font-size:18px;margin:0 0 16px;">{title}</h2>
  <p style="margin:0 0 24px;color:#6b7280;">{intro}</p>
  <div style="font-size:36px;font-weight:700;letter-spacing:8px;
              padding:16px 24px;background:#f3f4f6;border-radius:8px;
              text-align:center;">{code}</div>
  <p style="margin:24px 0 0;color:#9ca3af;font-size:13px;">
    验证码 {ttl_minutes} 分钟内有效；若非本人操作，请忽略本邮件。
  </p>
</div>"""


# ---------- 发码 ----------


async def _enforce_ip_limit(pool: asyncpg.Pool, client_ip: str) -> None:
    """发码 IP 分钟窗口限频（email_code_ip_window，语义同 ratelimit.py）。"""
    per_minute = settings.rate_limit_email_code_per_minute
    if per_minute <= 0:
        return
    async with pool.acquire() as conn:
        async with conn.transaction():
            row = await conn.fetchrow(
                """
                INSERT INTO email_code_ip_window (ip, window_start, count)
                VALUES ($1, date_trunc('minute', now()), 1)
                ON CONFLICT (ip, window_start)
                DO UPDATE SET count = email_code_ip_window.count + 1
                RETURNING count
                """,
                client_ip,
            )
            if row["count"] > per_minute:
                # 事务回滚撤销计数，与放行严格一致
                raise RateLimitError(MSG_RATE_LIMITED)
            if row["count"] == 1:
                await conn.execute(
                    """
                    DELETE FROM email_code_ip_window
                    WHERE ip = $1 AND window_start < date_trunc('minute', now())
                    """,
                    client_ip,
                )


async def _send_code(
    pool: asyncpg.Pool,
    *,
    email: str,
    client_ip: str,
    purpose: str,
    email_title: str,
    email_intro: str,
) -> None:
    """发码通用流程：IP 限频 → 防枚举（按 purpose 方向静默返回）→ 每日上限
    （按 email 不分 purpose 共享）→ 60s 重发（按 (email, purpose) 隔离）→
    生成/哈希/落库 → 发信。"""
    # 频控在最前：无论邮箱状态如何都消耗额度，防探测
    await _enforce_ip_limit(pool, client_ip)

    registered = await user_repo.get_user_by_email(pool, email) is not None
    if purpose == PURPOSE_REGISTER and registered:
        return  # 注册码只发给未注册邮箱，静默返回统一文案
    if purpose == PURPOSE_PASSWORD_RESET and not registered:
        return  # 重置码只发给已注册邮箱，静默返回统一文案

    # 每日上限按 email 不分 purpose：封顶单邮箱全天真实发信总量，防轰炸
    if await ev_repo.count_sent_today(pool, email) >= settings.email_code_daily_limit:
        raise RateLimitError(MSG_RATE_LIMITED)

    last = await ev_repo.get_latest_created_at(pool, email, purpose)
    if last is not None:
        elapsed = (datetime.now(UTC) - last["created_at"]).total_seconds()
        if elapsed < settings.email_code_resend_seconds:
            raise RateLimitError(MSG_RATE_LIMITED)

    code = generate_code()
    row = await ev_repo.insert_code(
        pool,
        email=email,
        code_hash=hash_refresh_token(code),
        purpose=purpose,
        ttl_minutes=settings.email_code_ttl_minutes,
    )
    # dev 调试通道：明文落 debug 列供 smoke/e2e 回读；双条件守卫，生产恒不写
    if settings.email_code_debug_plaintext and settings.app_env == "dev":
        await pool.execute(
            "UPDATE email_verification SET debug_plaintext = $1 WHERE id = $2",
            code, row["id"],
        )
    try:
        await asyncio.to_thread(
            email_sender.send_email,
            email,
            email_title,
            render_code_email(code, settings.email_code_ttl_minutes,
                              title=email_title, intro=email_intro),
        )
    except email_sender.EmailSendError as exc:
        # 已落库的码随旧码作废逻辑自然失效，用户重发即可——简单优于聪明
        raise AppError(MSG_SEND_FAILED) from exc
    # 日志纪律：明文码与 SMTP 密码永不进日志
    logger.info("验证码已发送", extra={"email": email, "purpose": purpose})


async def send_register_code(pool: asyncpg.Pool, email: str, client_ip: str) -> None:
    """发送注册验证码。所有拒绝路径要么 429，要么静默返回统一文案。"""
    await _send_code(
        pool, email=email, client_ip=client_ip, purpose=PURPOSE_REGISTER,
        email_title="KB SaaS 注册验证码", email_intro="请使用以下验证码完成注册：",
    )


async def send_reset_code(pool: asyncpg.Pool, email: str, client_ip: str) -> None:
    """发送密码重置验证码（MVP5）：只发给已注册邮箱，未注册静默返回统一文案。"""
    await _send_code(
        pool, email=email, client_ip=client_ip, purpose=PURPOSE_PASSWORD_RESET,
        email_title="KB SaaS 密码重置验证码", email_intro="请使用以下验证码重置密码：",
    )


# ---------- 校验与事务 ----------


async def verify_code(pool: asyncpg.Pool, email: str, code: str, purpose: str) -> str:
    """校验验证码（按 purpose 定位），返回验证码行 id（不消费——消费放在事务里）。

    过期/不存在/错码满上限/错码，一律同一句 400 文案，不作区分提示。
    """
    row = await ev_repo.get_active_code(pool, email, purpose)
    if row is None:
        raise BadRequestError(MSG_CODE_INVALID)
    if not secrets.compare_digest(row["code_hash"], hash_refresh_token(code)):
        attempts = await ev_repo.bump_attempts(pool, row["id"])
        if attempts >= settings.email_code_max_attempts:
            await ev_repo.invalidate_code(pool, row["id"])
        raise BadRequestError(MSG_CODE_INVALID)
    return row["id"]


async def register(
    pool: asyncpg.Pool, *, email: str, code: str, username: str, password: str
) -> asyncpg.Record:
    """验证码注册：消费码 + 建租户 + 建用户同一事务，成功后由路由层签发令牌。"""
    email = email.lower()
    row_id = await verify_code(pool, email, code, PURPOSE_REGISTER)
    try:
        async with pool.acquire() as conn:
            async with conn.transaction():
                await ev_repo.consume_code_conn(conn, row_id)
                return await user_repo.create_user_with_tenant_conn(
                    conn,
                    email=email,
                    username=username,
                    password_hash=password_hasher.hash(password),
                    tenant_name=f"{username}的默认空间",
                )
    except ConflictError:
        # 邮箱撞唯一约束（并发注册兜底）：事务回滚，验证码未被消费
        raise


async def reset_password(
    pool: asyncpg.Pool, *, email: str, code: str, new_password: str
) -> asyncpg.Record:
    """验证码重置密码（MVP5）：消费码 + 改密码哈希 + 吊销全部刷新令牌同一事务。

    密码变了旧会话必须死——盗用者拿着旧 refresh 也进不来（全端下线）；
    三个动作同事务，任何一步失败整体回滚（码不被烧、密码不变、会话还在）。
    返回用户行，路由层据此签发新令牌对（刚验证过邮箱身份，注册即登录同语义）。
    未注册邮箱无活跃码，verify_code 自然命中 400，无需特判。
    新密码与旧密码相同允许（不校验，避免泄露旧密码信息）。
    """
    email = email.lower()
    row_id = await verify_code(pool, email, code, PURPOSE_PASSWORD_RESET)
    async with pool.acquire() as conn:
        async with conn.transaction():
            await ev_repo.consume_code_conn(conn, row_id)
            user = await user_repo.update_password_conn(
                conn, email=email, password_hash=password_hasher.hash(new_password)
            )
            await user_repo.revoke_all_refresh_tokens_conn(conn, str(user["id"]))
    return user
