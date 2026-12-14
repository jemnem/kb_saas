"""用户与租户归属、刷新令牌的存取（Stage 4）。

规则：
- 仓储层只做数据存取：不做"欠费能不能登录"这类业务判断（那是依赖层的活），
  但约束冲突（重名）属于数据层事实，在这里就近翻译成 AppError。
- 所有 SQL 参数化，绝不拼接；"user" 是 SQL 保留字，表名必须带引号。
- 多表写入（注册 = 建租户 + 建用户）必须包在一个事务里：只建租户没建用户
  的半写状态比彻底失败更糟。
- 令牌查询把"过期/已用/已吊销"作为 WHERE 条件而不是查出来再 if：
  竞争窗口下查出来再判断会有已作废令牌被放行的空隙。
"""

from __future__ import annotations

from datetime import UTC, datetime

import asyncpg
from asyncpg.exceptions import UniqueViolationError

from app.errors import ConflictError

# 返回行的列清单（调用方按这些键取值）：
# 用户行: id, tenant_id, email, username, role, password_hash, created_at
# 归属行: id, tenant_id, email, username, role, password_hash, tenant_name, tenant_status

_USER_COLS = 'u.id, u.tenant_id, u.email, u.username, u.role, u.password_hash, u.created_at'
# INSERT ... RETURNING 上下文里没有表别名，列名必须裸写
_USER_RETURN_COLS = 'id, tenant_id, email, username, role, password_hash, created_at'


async def get_user_by_email(pool: asyncpg.Pool, email: str) -> asyncpg.Record | None:
    """登录路径：按邮箱查用户（含密码哈希）。不存在返回 None（调用方统一报 401）。

    MVP4 起邮箱是唯一登录账号（落库前已统一小写），查询不再做 lower 处理——
    防御性 lower 会掩盖写入侧的归一漏洞，归一只在写入边界做一次。
    """
    return await pool.fetchrow(
        f'SELECT {_USER_COLS} FROM "user" u WHERE u.email = $1',
        email,
    )


async def get_user_with_tenant(pool: asyncpg.Pool, user_id: str) -> asyncpg.Record | None:
    """认证后每请求调用：用户 + 归属租户的状态一次查出（认证链 ①→② 的查询）。

    返回 None 表示用户已不存在（令牌还有效但账号被删）。
    tenant_status 由调用方判断（suspended/closed → 拒绝服务），仓储不替业务做决定。
    """
    return await pool.fetchrow(
        f'''
        SELECT {_USER_COLS}, t.name AS tenant_name, t.status AS tenant_status
        FROM "user" u
        JOIN tenant t ON t.id = u.tenant_id
        WHERE u.id = $1
        ''',
        user_id,
    )


async def create_user_with_tenant(
    pool: asyncpg.Pool,
    *,
    email: str,
    username: str,
    password_hash: str,
    tenant_name: str,
) -> asyncpg.Record:
    """注册：隐式租户模式——一个事务里建默认租户 + owner 用户。

    返回新用户行。邮箱冲突抛 ConflictError（唯一约束是数据层事实）。
    email 必须已归一小写（归一在服务层写入边界做，仓储不做二次处理）。
    """
    async with pool.acquire() as conn:
        async with conn.transaction():
            return await create_user_with_tenant_conn(
                conn,
                email=email, username=username,
                password_hash=password_hash, tenant_name=tenant_name,
            )


async def create_user_with_tenant_conn(
    conn: asyncpg.Connection,
    *,
    email: str,
    username: str,
    password_hash: str,
    tenant_name: str,
) -> asyncpg.Record:
    """事务内变体：调用方持有外层事务（如"消费验证码 + 建用户"同事务）。

    冲突抛 ConflictError 令外层事务回滚——验证码不会被白烧。
    """
    tenant_id = await conn.fetchval(
        "INSERT INTO tenant (name) VALUES ($1) RETURNING id",
        tenant_name,
    )
    try:
        return await conn.fetchrow(
            f'''
            INSERT INTO "user" (tenant_id, email, username, role, password_hash)
            VALUES ($1, $2, $3, 'owner', $4)
            RETURNING {_USER_RETURN_COLS}
            ''',
            tenant_id, email, username, password_hash,
        )
    except UniqueViolationError as exc:
        raise ConflictError("该邮箱已被注册", details={"email": email}) from exc


async def update_password_conn(
    conn: asyncpg.Connection, *, email: str, password_hash: str
) -> asyncpg.Record:
    """事务内改密码（MVP5 重置密码）：返回用户行，调用方据此签发新令牌。

    外层事务与消费验证码、吊销令牌同事务：任一步失败整体回滚。
    邮箱不存在时 fetchrow 返回 None（正常链路不会发生——发码/校验已确认注册，
    返回 None 视为数据异常交给调用方处理）。
    """
    return await conn.fetchrow(
        f'''
        UPDATE "user" SET password_hash = $1
        WHERE email = $2
        RETURNING {_USER_RETURN_COLS}
        ''',
        password_hash, email,
    )


# ---------- 刷新令牌 ----------


async def insert_refresh_token(
    pool: asyncpg.Pool,
    *,
    user_id: str,
    token_hash: str,
    expires_at: datetime,
) -> None:
    await pool.execute(
        '''
        INSERT INTO refresh_token (user_id, token_hash, expires_at)
        VALUES ($1, $2, $3)
        ''',
        user_id, token_hash, expires_at,
    )


async def get_valid_refresh_token(
    pool: asyncpg.Pool, token_hash: str
) -> asyncpg.Record | None:
    """取"现在可换新访问令牌"的刷新令牌：未过期、未轮换、未吊销。

    三个排除条件都在 WHERE 里，作废令牌根本没有被读出来的机会。
    """
    return await pool.fetchrow(
        '''
        SELECT id, user_id, expires_at, used_at IS NOT NULL AS was_used,
               revoked_at IS NOT NULL AS was_revoked
        FROM refresh_token
        WHERE token_hash = $1
          AND expires_at > now()
          AND used_at IS NULL
          AND revoked_at IS NULL
        ''',
        token_hash,
    )


async def get_refresh_token_row(
    pool: asyncpg.Pool, token_hash: str
) -> asyncpg.Record | None:
    """按哈希取令牌原始行（不看有效性）——刷新接口用于区分"无效"与"重放"。"""
    return await pool.fetchrow(
        '''
        SELECT id, user_id, expires_at,
               used_at IS NOT NULL AS was_used,
               revoked_at IS NOT NULL AS was_revoked
        FROM refresh_token
        WHERE token_hash = $1
        ''',
        token_hash,
    )


async def mark_refresh_token_used(pool: asyncpg.Pool, token_id: str) -> None:
    """轮换：旧令牌标记已用，下次出现即拒绝（防重放）。"""
    await pool.execute(
        "UPDATE refresh_token SET used_at = $1 WHERE id = $2",
        datetime.now(UTC), token_id,
    )


async def revoke_all_refresh_tokens(pool: asyncpg.Pool, user_id: str) -> int:
    """吊销某用户全部未作废令牌（登出全端 / 盗用响应）。返回吊销条数。"""
    return await pool.execute(
        '''
        UPDATE refresh_token
        SET revoked_at = $1
        WHERE user_id = $2 AND revoked_at IS NULL AND used_at IS NULL
        ''',
        datetime.now(UTC), user_id,
    )


async def revoke_all_refresh_tokens_conn(
    conn: asyncpg.Connection, user_id: str
) -> str:
    """事务内变体（MVP5 重置密码）：吊销与改密码同事务，回滚时会话状态也还原。"""
    return await conn.execute(
        '''
        UPDATE refresh_token
        SET revoked_at = $1
        WHERE user_id = $2 AND revoked_at IS NULL AND used_at IS NULL
        ''',
        datetime.now(UTC), user_id,
    )
