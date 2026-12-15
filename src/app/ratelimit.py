"""PG 窗口表限流器：按租户约束突发请求频率（429）。

固定分钟窗口（date_trunc 对齐）：所有实例读写同一 PG 账本，云上自动扩容
（多副本）下限流依然准确。窗口翻转（count=1）时顺带清理该租户的过期窗口行，
免定时任务。被拒请求随事务回滚撤销计数（不消耗"机会"），与配额语义一致。

窗口边界说明：固定窗口最坏放行 2×per_minute 的瞬时突发（上一分钟末尾 +
本分钟开头），对"保护模型预算"的语义足够；真滑动窗口需逐请求记行，量大，
规模上来（QPS 上千或限流查询挤占连接池）再评估 Redis INCR+EXPIRE。
只挂模型消耗类接口（查询/入库），纯 CRUD 不限——限的是预算不是功能。
"""

from __future__ import annotations

from datetime import UTC, datetime

import asyncpg

from app.errors import RateLimitError


async def enforce_rate_limit(
    pool: asyncpg.Pool, tenant_id: str, kind: str, *, per_minute: int
) -> None:
    """分钟窗口判定：当前窗口内该租户该类别请求超过 per_minute 抛 429。"""
    if per_minute <= 0:
        return  # 0 或负数表示不限

    async with pool.acquire() as conn:
        async with conn.transaction():
            row = await conn.fetchrow(
                """
                INSERT INTO rate_limit_window (tenant_id, kind, window_start, count)
                VALUES ($1, $2, date_trunc('minute', now()), 1)
                ON CONFLICT (tenant_id, kind, window_start)
                DO UPDATE SET count = rate_limit_window.count + 1
                RETURNING count, window_start
                """,
                tenant_id,
                kind,
            )
            count = row["count"]
            if count > per_minute:
                # 被拒请求随事务回滚撤销计数（不消耗"机会"）；窗口信息必须在
                # raise（回滚）前算好挂到异常上——回滚后窗口行已不可信。
                # window_start 是 DB 的 date_trunc('minute', now())，时区 aware，
                # 与应用 UTC datetime 直接相减不猜时区。
                elapsed = int(
                    (datetime.now(UTC) - row["window_start"]).total_seconds()
                )
                raise RateLimitError(
                    f"请求过于频繁，每分钟最多 {per_minute} 次，请稍后再试",
                    retry_after=max(0, 60 - elapsed),
                    limit=per_minute,
                )
            if count == 1:
                # 新窗口开始：顺带清掉该租户该类别的过期窗口行
                await conn.execute(
                    """
                    DELETE FROM rate_limit_window
                    WHERE tenant_id = $1 AND kind = $2
                      AND window_start < date_trunc('minute', now())
                    """,
                    tenant_id,
                    kind,
                )
