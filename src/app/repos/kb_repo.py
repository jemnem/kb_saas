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


async def get_language_by_workspace(pool: asyncpg.Pool, workspace: str) -> str | None:
    """按 workspace 读抽取语言（MVP7）：实例注册表建实例时注入 addon_params 用。

    仅在实例缓存未命中时调用（一个实例一次），workspace 有唯一索引。
    """
    return await pool.fetchval(
        "SELECT language FROM kb WHERE workspace = $1",
        workspace,
    )


async def create_kb(
    pool: asyncpg.Pool, *, tenant_id: str, name: str, language: str, workspace: str
) -> asyncpg.Record:
    """插入知识库元数据。workspace 由服务层生成（全局唯一，撞库即串库）。

    language 为抽取语言（MVP7，'zh'/'en'，建后不可改），API 层 Literal 校验，
    DB CHECK 兜底。(tenant_id, name) 唯一冲突由调用方捕获 UniqueViolationError
    转业务语义，仓储层不做业务判断。
    """
    return await pool.fetchrow(
        """
        INSERT INTO kb (tenant_id, name, language, workspace)
        VALUES ($1, $2, $3, $4)
        RETURNING id, tenant_id, name, language, workspace, created_at
        """,
        tenant_id,
        name,
        language,
        workspace,
    )


async def list_by_tenant(pool: asyncpg.Pool, tenant_id: str) -> list[asyncpg.Record]:
    """按租户列知识库。列表页一律带 tenant_id 过滤（多租户铁律）。"""
    return await pool.fetch(
        "SELECT id, name, language, created_at FROM kb WHERE tenant_id = $1 ORDER BY created_at",
        tenant_id,
    )


async def delete_kb(pool: asyncpg.Pool, kb_id: str) -> None:
    await pool.execute("DELETE FROM kb WHERE id = $1", kb_id)
