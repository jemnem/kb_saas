"""PAT（api_key 表）存取——MVP6 Stage 3 的第三类凭证数据层。

规则：
- key_hash 用 SHA-256 而非 argon2：PAT 是 secrets.token_urlsafe(32) 生成的
  256-bit 高熵随机 token，穷举空间大到暴力枚举无意义，慢哈希只会拖累
  每请求一次的鉴权查询（与密码不同——密码熵低才需要 argon2 抗爆破）。
- 明文永不落库：入库的只有 sha256 hex 与 prefix（明文前 12 字符，列表识别用）。
- 鉴权路径每请求回库查 key 行（get_by_hash + revoked_at 判断在调用方）：
  吊销即时生效（下一条请求即 401）是契约，绝不给 key 行加进程内缓存。
- last_used_at 节流更新在 SQL 条件里完成（>60s 才写）：先读再判有竞争窗口，
  条件 UPDATE 原子且省一次往返，丢一次更新无害（蓝本明确不强一致）。
"""

from __future__ import annotations

import asyncpg

# 返回行的列清单（调用方按这些键取值）：
# 鉴权行: id, user_id, scope, prefix, revoked_at（prefix 供鉴权日志用，明文不落日志）
# 列表行: id, name, scope, prefix, created_at, last_used_at, revoked_at

_API_KEY_COLS = "id, user_id, name, scope, prefix, created_at, last_used_at, revoked_at"


async def get_by_hash(pool: asyncpg.Pool, key_hash: str) -> asyncpg.Record | None:
    """鉴权路径：按 sha256(明文) 查 key 行。返回 None = 未知令牌（调用方统一 401）。

    revoked_at 由调用方判断并统一 401——"不存在"与"已吊销"不区分响应，
    防枚举。每请求回库，不做任何缓存。
    """
    return await pool.fetchrow(
        "SELECT id, user_id, scope, prefix, revoked_at FROM api_key WHERE key_hash = $1",
        key_hash,
    )


async def create(
    pool: asyncpg.Pool,
    *,
    user_id: str,
    name: str,
    scope: str,
    key_hash: str,
    prefix: str,
) -> asyncpg.Record:
    """落一把新 Key。返回完整行（不含明文——明文只在 service 返回值出现一次）。"""
    return await pool.fetchrow(
        f"""
        INSERT INTO api_key (user_id, name, scope, key_hash, prefix)
        VALUES ($1, $2, $3, $4, $5)
        RETURNING {_API_KEY_COLS}
        """,
        user_id, name, scope, key_hash, prefix,
    )


async def list_by_user(pool: asyncpg.Pool, user_id: str) -> list[asyncpg.Record]:
    """本人 Key 列表（含已吊销，前端据此展示状态），创建时间倒序。

    不回 key_hash 也不回明文——列表响应里只有 prefix 元数据。
    """
    return await pool.fetch(
        f"""
        SELECT {_API_KEY_COLS}
        FROM api_key
        WHERE user_id = $1
        ORDER BY created_at DESC
        """,
        user_id,
    )


async def count_active(pool: asyncpg.Pool, user_id: str) -> int:
    """本人活跃（未吊销）Key 数量——生成前的上限检查（单用户 20 把）。"""
    return await pool.fetchval(
        "SELECT count(*) FROM api_key WHERE user_id = $1 AND revoked_at IS NULL",
        user_id,
    )


async def find_owned(pool: asyncpg.Pool, *, key_id: str, user_id: str) -> asyncpg.Record | None:
    """按 id 查本人 Key 行（吊销前区分 404 与"已吊销再吊销 409"用）。"""
    return await pool.fetchrow(
        "SELECT id, revoked_at FROM api_key WHERE id = $1 AND user_id = $2",
        key_id, user_id,
    )


async def revoke(pool: asyncpg.Pool, *, key_id: str, user_id: str) -> bool:
    """吊销本人未吊销的 Key：置 revoked_at=now()。返回是否真的吊销了。

    revoked_at IS NULL 在 WHERE 里：并发重复吊销只有一方返回 true，
    另一方由调用方转为 409（非法状态迁移）。
    """
    result = await pool.execute(
        """
        UPDATE api_key
        SET revoked_at = now()
        WHERE id = $1 AND user_id = $2 AND revoked_at IS NULL
        """,
        key_id, user_id,
    )
    # asyncpg 的 execute 返回 "UPDATE <n>"；条件更新不命中时 n 为 0
    return result.split()[-1] != "0"


async def touch_last_used(pool: asyncpg.Pool, key_id: str) -> None:
    """节流更新 last_used_at：距上次 >60s 才写库（SQL 条件原子完成）。

    防每请求一写放大连接池压力；60s 内的更新丢弃无害（蓝本预留）。
    """
    await pool.execute(
        """
        UPDATE api_key
        SET last_used_at = now()
        WHERE id = $1
          AND (last_used_at IS NULL OR last_used_at <= now() - interval '60 seconds')
        """,
        key_id,
    )
