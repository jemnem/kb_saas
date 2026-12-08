"""知识库元数据存取（Stage 4 起步，Stage 5 扩展完整增删查）。

规则：workspace 只允许从 kb 行读出——它是引擎存储命名空间，
任何"从请求参数带 workspace"的写法都会导致串库，一律禁止。
"""

from __future__ import annotations

import asyncpg


async def get_kb_by_id(pool: asyncpg.Pool, kb_id: str) -> asyncpg.Record | None:
    """按 id 查知识库元数据。返回行：id, tenant_id, workspace, name。"""
    return await pool.fetchrow(
        "SELECT id, tenant_id, workspace, name FROM kb WHERE id = $1",
        kb_id,
    )
