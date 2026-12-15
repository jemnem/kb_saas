"""租户配额：按日累计用量判定（服务层职责，不属于认证层）。

分层理由：认证回答"你是谁、归哪个客户"；配额回答"这个租户今天还剩多少
预算"——是业务规则，随套餐变化，放认证层会把商业逻辑焊死在安全层里。

计数是"请求开始即计"（宁严勿松）：查询/入库失败也计入消耗，
因为 LLM 调用本身的花费已经发生。跨重启持久（PG UPSERT）。

粒度：计数行按 (tenant, day, kind, user) 记录——留下"谁消耗的"审计线索；
判定按租户 SUM 聚合（预算按租户收口，同租户成员共享额度）。
判定与自增放同一事务：超限抛异常 → 事务回滚撤销自增，无超卖。
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta

import asyncpg

from app.config import settings
from app.errors import RateLimitError
from app.logging import get_logger

logger = get_logger(__name__)

_KIND_QUOTA = {
    "query": lambda: settings.quota_query_per_day,
    "upload": lambda: settings.quota_upload_per_day,
}

_KIND_LABEL = {"query": "问答", "upload": "入库"}


async def check_and_consume(
    pool: asyncpg.Pool, *, tenant_id: str, user_id: str, kind: str
) -> None:
    """事务内自增+聚合判定：超日配额抛 429（自增随事务回滚撤销）。"""
    limit = _KIND_QUOTA[kind]()
    if limit <= 0:
        return  # 0 或负数表示不限

    async with pool.acquire() as conn:
        async with conn.transaction():
            await conn.execute(
                """
                INSERT INTO usage_counter (tenant_id, day, kind, user_id, count)
                VALUES ($1, $2, $3, $4, 1)
                ON CONFLICT (tenant_id, day, kind, user_id)
                DO UPDATE SET count = usage_counter.count + 1
                """,
                tenant_id,
                date.today(),
                kind,
                user_id,
            )
            total = await conn.fetchval(
                """
                SELECT COALESCE(SUM(count), 0) FROM usage_counter
                WHERE tenant_id = $1 AND day = $2 AND kind = $3
                """,
                tenant_id,
                date.today(),
                kind,
            )
            if total > limit:
                # 被拒请求随事务回滚撤销自增，计数与放行严格一致。retry_after
                # 用距次日 00:00（本地时区）秒数：与 usage_counter.day =
                # date.today() 同源，"明天再试"与计数翻转严格对齐（文档 D10 口径）。
                midnight = datetime.combine(date.today() + timedelta(days=1), time.min)
                retry_after = max(0, int((midnight - datetime.now()).total_seconds()))
                raise RateLimitError(
                    f"今日{_KIND_LABEL[kind]}次数已达上限（{limit} 次），请明天再试",
                    retry_after=retry_after,
                    limit=limit,
                )

    logger.info(
        "配额计数",
        extra={"tenant_id": tenant_id, "user_id": user_id, "kind": kind, "total": total, "limit": limit},
    )
