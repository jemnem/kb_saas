"""邮箱验证码的存取（MVP4）。一律 tenant 无关——发码发生在认证之前。

规则：
- 表里只存哈希，明文码在服务层生成、发信后即丢弃，绝不落到本模块日志。
- "同一邮箱只留一个活跃码"：插新码前把该邮箱未消费旧码全部置
  consumed_at（作废），杜绝多码并存时"哪个码有效"的歧义。
- 过期行清理挂在 insert_code 里顺带做（删除 1 天前的过期行），不引入定时任务。
- 时间基准统一 UTC：asyncpg 返回的 TIMESTAMPTZ 是 aware datetime，
  与 datetime.now(UTC) 直接比较；当日计数用 PG 侧 (AT TIME ZONE 'UTC')::date。
"""

from __future__ import annotations

import asyncpg

_EMAIL_CODE_TABLE = "email_verification"


async def insert_code(
    pool: asyncpg.Pool,
    *,
    email: str,
    code_hash: str,
    purpose: str,
    ttl_minutes: int,
) -> asyncpg.Record:
    """写入新验证码行：同邮箱同用途旧活跃码先作废，顺带清理过期行。

    返回新行（id / expires_at / created_at），服务层据此判断重发间隔。
    """
    async with pool.acquire() as conn:
        async with conn.transaction():
            # 作废旧活跃码（未消费的置 consumed_at），保证"最新一码才有效"
            await conn.execute(
                f'''
                UPDATE {_EMAIL_CODE_TABLE}
                SET consumed_at = now()
                WHERE email = $1 AND purpose = $2 AND consumed_at IS NULL
                ''',
                email, purpose,
            )
            # 过期行（超过 1 天）顺带清理，表不无限膨胀
            await conn.execute(
                f'''
                DELETE FROM {_EMAIL_CODE_TABLE}
                WHERE expires_at < now() - interval '1 day'
                '''
            )
            return await conn.fetchrow(
                f'''
                INSERT INTO {_EMAIL_CODE_TABLE} (email, code_hash, purpose, expires_at)
                VALUES ($1, $2, $3, now() + make_interval(mins => $4))
                RETURNING id, email, code_hash, purpose, attempts, expires_at,
                          consumed_at, created_at
                ''',
                email, code_hash, purpose, ttl_minutes,
            )


async def get_active_code(
    pool: asyncpg.Pool, email: str, purpose: str
) -> asyncpg.Record | None:
    """取最新未消费未过期行。无活跃码返回 None（调用方统一报 400）。"""
    return await pool.fetchrow(
        f'''
        SELECT id, code_hash, attempts, expires_at, created_at
        FROM {_EMAIL_CODE_TABLE}
        WHERE email = $1 AND purpose = $2
          AND consumed_at IS NULL
          AND expires_at > now()
        ORDER BY created_at DESC
        LIMIT 1
        ''',
        email, purpose,
    )


async def get_latest_created_at(
    pool: asyncpg.Pool, email: str, purpose: str
) -> asyncpg.Record | None:
    """取该邮箱最近一次发码时间（不管行状态）——60s 重发间隔判定用。

    已消费/已作废/已过期行的 created_at 也算"发过"：拦截的是发送行为本身。
    """
    return await pool.fetchrow(
        f'''
        SELECT created_at FROM {_EMAIL_CODE_TABLE}
        WHERE email = $1 AND purpose = $2
        ORDER BY created_at DESC
        LIMIT 1
        ''',
        email, purpose,
    )


async def bump_attempts(pool: asyncpg.Pool, row_id: str) -> int:
    """错码累计 +1，返回新 attempts（调用方满上限时调 invalidate_code 作废）。"""
    return await pool.fetchval(
        f'''
        UPDATE {_EMAIL_CODE_TABLE}
        SET attempts = attempts + 1
        WHERE id = $1
        RETURNING attempts
        ''',
        row_id,
    )


async def consume_code(pool: asyncpg.Pool, row_id: str) -> None:
    """一次性消费：标记 consumed_at。独立调用（外层无事务）时用。"""
    async with pool.acquire() as conn:
        await consume_code_conn(conn, row_id)


async def consume_code_conn(conn: asyncpg.Connection, row_id: str) -> None:
    """事务内消费：注册事务里与建用户同事务，冲突回滚时不烧码。"""
    await conn.execute(
        f'UPDATE {_EMAIL_CODE_TABLE} SET consumed_at = now() WHERE id = $1',
        row_id,
    )


async def invalidate_code(pool: asyncpg.Pool, row_id: str) -> None:
    """作废：错码满上限、过期发现等场景，行为与消费相同（consumed_at 置位）。"""
    await pool.execute(
        f'UPDATE {_EMAIL_CODE_TABLE} SET consumed_at = now() WHERE id = $1',
        row_id,
    )


async def count_sent_today(pool: asyncpg.Pool, email: str) -> int:
    """当日（UTC 日历日）已发码行数——每邮箱每日上限判定。

    行状态无关：已消费/已作废的行也算"今天发过"，拦截的是发送行为。
    """
    return await pool.fetchval(
        f'''
        SELECT count(*) FROM {_EMAIL_CODE_TABLE}
        WHERE email = $1
          AND (created_at AT TIME ZONE 'UTC')::date
              = (now() AT TIME ZONE 'UTC')::date
        ''',
        email,
    )
