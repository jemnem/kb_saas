"""数据库连接池——进程一份 asyncpg 池，所有仓储层从这里取连接。

规则：
- 池是进程级单例：启动时 init（Stage 3 lifespan 调），关闭时 close，业务代码只 get_pool。
- 连接串归正在这里做：env 里是 SQLAlchemy 风格的 postgresql+asyncpg://，
  asyncpg 只认 postgresql://，差异不外泄给调用方。
- 仓储层用 pool.fetch/fetchrow/execute 即可（短查询自动借还连接）；
  多语句事务才显式 acquire + transaction，用完必须释放。
- 任何模块不得自己 asyncpg.connect 散连接——绕过池等于绕过并发上限。
"""

from __future__ import annotations

import asyncpg

from app.config import settings
from app.logging import get_logger

logger = get_logger(__name__)

_pool: asyncpg.Pool | None = None

# 默认连接参数：MVP 规模 10 个连接足够，超限请求在池里排队而不是压垮 PG
POOL_MIN_SIZE = 1
POOL_MAX_SIZE = 10
COMMAND_TIMEOUT_SECONDS = 30


def _normalize_dsn(url: str) -> str:
    """postgresql+asyncpg:// → postgresql://（asyncpg 不认带驱动的 scheme）。"""
    return url.replace("postgresql+asyncpg://", "postgresql://", 1)


async def init_pool() -> asyncpg.Pool:
    """创建连接池并做一次 SELECT 1 自检——失败快速崩溃，不带病启动。"""
    global _pool
    if _pool is not None:
        return _pool
    _pool = await asyncpg.create_pool(
        dsn=_normalize_dsn(settings.database_url),
        min_size=POOL_MIN_SIZE,
        max_size=POOL_MAX_SIZE,
        command_timeout=COMMAND_TIMEOUT_SECONDS,
    )
    await check_db()
    logger.info("数据库连接池就绪", extra={"max_size": POOL_MAX_SIZE})
    return _pool


async def close_pool() -> None:
    """进程退出/优雅停机时调用；池不存在则跳过。"""
    global _pool
    if _pool is not None:
        await _pool.close()
        _pool = None
        logger.info("数据库连接池已关闭")


def get_pool() -> asyncpg.Pool:
    """仓储层取池。未初始化就调用属于编程错误，直接抛出。"""
    if _pool is None:
        raise RuntimeError("数据库连接池未初始化：先在应用启动时调用 init_pool()")
    return _pool


async def check_db() -> bool:
    """就绪探针：SELECT 1 通了才算 DB 可用（Stage 3 的 /ready 用）。"""
    assert _pool is not None
    await _pool.fetchval("SELECT 1")
    return True
