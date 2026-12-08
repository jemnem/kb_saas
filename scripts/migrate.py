"""极简迁移脚本：按文件名顺序执行 migrations/*.sql，登记表防重复执行。

用法（项目根目录）：
    /Users/jeminem/miniconda3/envs/kb-saas/bin/python scripts/migrate.py

不用 alembic 的理由：MVP 只有顺序 SQL 文件，登记表 + 幂等执行已满足需求；
等迁移出现"要回滚/要改历史文件"的需求时再上工具。
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import asyncpg

# 复用应用配置与 DSN 归一逻辑
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from app.config import settings  # noqa: E402
from app.database import _normalize_dsn  # noqa: E402
from app.logging import configure_logging, get_logger  # noqa: E402

MIGRATIONS_DIR = Path(__file__).resolve().parent.parent / "migrations"
logger = get_logger("migrate")


async def migrate() -> None:
    files = sorted(MIGRATIONS_DIR.glob("*.sql"))
    if not files:
        logger.warning("migrations 目录下没有 SQL 文件")
        return

    conn = await asyncpg.connect(dsn=_normalize_dsn(settings.database_url))
    try:
        # 先确保登记表存在（001 自己也会建，这里兜底顺序问题）
        await conn.execute(
            "CREATE TABLE IF NOT EXISTS schema_migrations ("
            "id integer PRIMARY KEY, name text NOT NULL, "
            "applied_at timestamptz NOT NULL DEFAULT now())"
        )
        applied = {
            row["id"] for row in await conn.fetch("SELECT id FROM schema_migrations")
        }

        for path in files:
            mid = int(path.stem.split("_", 1)[0])  # 001_init.sql → 1
            if mid in applied:
                logger.info("跳过已应用", extra={"migration": path.name})
                continue
            async with conn.transaction():
                await conn.execute(path.read_text(encoding="utf-8"))
                await conn.execute(
                    "INSERT INTO schema_migrations (id, name) VALUES ($1, $2)",
                    mid, path.name,
                )
            logger.info("应用迁移", extra={"migration": path.name})
    finally:
        await conn.close()

    logger.info("迁移完成", extra={"total": len(files)})


if __name__ == "__main__":
    configure_logging()
    asyncio.run(migrate())
