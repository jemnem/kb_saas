"""注册验证码业务编排（MVP4）：发码 / 校验 / 注册事务。

规则：
- 防枚举三件套：发码统一文案（成功与"邮箱已注册"同响应）、频控检查在防枚举
  判断之前（已注册邮箱也消耗 IP 额度，堵"用频控响应探测频控边界"的侧信道）、
  登录 401 统一文案（在路由层，复用既有 dummy hash 时序对齐）。
- 验证码只存 SHA-256 哈希（复用 hash_refresh_token 同款），比对用
  secrets.compare_digest 防时序侧信道；明文码只活在内存与邮件正文里，不进日志。
- 消费验证码与建用户必须同一事务同一连接：唯一约束冲突回滚时码不被烧掉。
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

_PURPOSE = "register"

# 对外契约文案：一经发布不改（客户端做程序化判断靠 errors.code，文案只求稳定）
MSG_CODE_SENT = "若该邮箱可用，验证码已发送，请查收"
MSG_CODE_INVALID = "验证码错误或已失效"
MSG_RATE_LIMITED = "发送过于频繁，请稍后再试"
MSG_SEND_FAILED = "邮件发送失败，请稍后重试"


def generate_code() -> str:
    """6 位数字码：secrets 而非 random（码可换取账号），%06d 保前导零。"""
    return f"{secrets.randbelow(1_000_000):06d}"


def render_code_email(code: str, ttl_minutes: int) -> str:
    """验证码邮件正文：简洁 HTML，大字号展示码 + 有效期 + 免责提示。"""
    return f"""\
<div style="font-family:-apple-system,'Segoe UI','PingFang SC',sans-serif;
            max-width:480px;margin:0 auto;padding:32px 24px;color:#1f2937;">
  <h2 style="font-size:18px;margin:0 0 16px;">KB SaaS 注册验证码</h2>
  <p style="margin:0 0 24px;color:#6b7280;">请使用以下验证码完成注册：</p>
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


async def send_register_code(pool: asyncpg.Pool, email: str, client_ip: str) -> None:
    """发送注册验证码。所有拒绝路径要么 429，要么静默返回统一文案。"""
    # 频控在最前：无论邮箱状态如何都消耗额度，防探测
    await _enforce_ip_limit(pool, client_ip)

    # 防枚举：已注册邮箱不发码，静默返回（响应仍是 200 统一文案）
    if await user_repo.get_user_by_email(pool, email) is not None:
        return

    if await ev_repo.count_sent_today(pool, email) >= settings.email_code_daily_limit:
        raise RateLimitError(MSG_RATE_LIMITED)

    last = await ev_repo.get_latest_created_at(pool, email, _PURPOSE)
    if last is not None:
        elapsed = (datetime.now(UTC) - last["created_at"]).total_seconds()
        if elapsed < settings.email_code_resend_seconds:
            raise RateLimitError(MSG_RATE_LIMITED)

    code = generate_code()
    row = await ev_repo.insert_code(
        pool,
        email=email,
        code_hash=hash_refresh_token(code),
        purpose=_PURPOSE,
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
            "KB SaaS 注册验证码",
            render_code_email(code, settings.email_code_ttl_minutes),
        )
    except email_sender.EmailSendError as exc:
        # 已落库的码随旧码作废逻辑自然失效，用户重发即可——简单优于聪明
        raise AppError(MSG_SEND_FAILED) from exc
    # 日志纪律：明文码与 SMTP 密码永不进日志
    logger.info("注册验证码已发送", extra={"email": email})


# ---------- 校验与注册 ----------


async def verify_register_code(pool: asyncpg.Pool, email: str, code: str) -> str:
    """校验注册码，返回验证码行 id（不消费——消费放在注册事务里）。

    过期/不存在/错码满上限/错码，一律同一句 400 文案，不作区分提示。
    """
    row = await ev_repo.get_active_code(pool, email, _PURPOSE)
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
    row_id = await verify_register_code(pool, email, code)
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
