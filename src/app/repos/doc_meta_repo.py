"""文档元数据仓储（显示名称 + 描述，业务层展示覆盖）。

规则：doc_id 是"文件名哈希"，仅在同一 kb 内有意义，主键 = (kb_id, doc_id)；
kb 删除由外键级联清理；文档删除由服务层显式清理（见 doc_service.delete_document）。
"""

from __future__ import annotations

import asyncpg


async def get(
    pool: asyncpg.Pool, *, kb_id: str, doc_id: str
) -> asyncpg.Record | None:
    """取单条元数据（不存在返回 None）。"""
    return await pool.fetchrow(
        "SELECT kb_id, doc_id, display_name, description, updated_at"
        " FROM doc_meta WHERE kb_id = $1 AND doc_id = $2",
        kb_id,
        doc_id,
    )


async def get_map(
    pool: asyncpg.Pool, *, kb_id: str, doc_ids: list[str]
) -> dict[str, asyncpg.Record]:
    """批量取元数据（列表页合并展示用），返回 doc_id → 行 的映射。"""
    if not doc_ids:
        return {}
    rows = await pool.fetch(
        "SELECT doc_id, display_name, description"
        " FROM doc_meta WHERE kb_id = $1 AND doc_id = ANY($2)",
        kb_id,
        doc_ids,
    )
    return {r["doc_id"]: r for r in rows}


async def upsert(
    pool: asyncpg.Pool,
    *,
    kb_id: str,
    doc_id: str,
    tenant_id: str,
    user_id: str,
    display_name: str | None,
    description: str | None,
) -> asyncpg.Record:
    """写入元数据（全量覆盖式：服务层已把"未提供的字段"并上现值）。

    文档删除后重传同名文件（doc_id 相同）时旧行可能残留：upsert 直接覆盖，
    与"删除即清 meta"的常规路径叠加后不会出现错挂名。
    """
    return await pool.fetchrow(
        """
        INSERT INTO doc_meta (kb_id, doc_id, tenant_id, display_name, description, updated_by)
        VALUES ($1, $2, $3, $4, $5, $6)
        ON CONFLICT (kb_id, doc_id) DO UPDATE
        SET display_name = EXCLUDED.display_name,
            description = EXCLUDED.description,
            updated_by = EXCLUDED.updated_by,
            updated_at = now()
        RETURNING kb_id, doc_id, display_name, description, updated_at
        """,
        kb_id,
        doc_id,
        tenant_id,
        display_name,
        description,
        user_id,
    )


async def delete(pool: asyncpg.Pool, *, kb_id: str, doc_id: str) -> bool:
    """删除文档时同步清理（返回是否真的删了行）。"""
    tag = await pool.execute(
        "DELETE FROM doc_meta WHERE kb_id = $1 AND doc_id = $2", kb_id, doc_id
    )
    return tag == "DELETE 1"
