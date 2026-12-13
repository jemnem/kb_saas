"""摘录仓储（MVP2 片段收藏）——个人资产的持久化读写。

规则：excerpt 是个人资产，任何查询都必须带 tenant_id + user_id 过滤；
漏掉 user_id 就变成租户内共享，越权暴露（同一租户内他人不可见）。
JSONB 列写入走 json.dumps，读回是 str（asyncpg 默认行为），解析交给调用方。
"""

from __future__ import annotations

import asyncpg


async def create(
    pool: asyncpg.Pool,
    *,
    tenant_id: str,
    user_id: str,
    kb_id: str,
    title: str,
    content: str,
    source_session_id: str | None,
    source_msg_refs: str,
) -> asyncpg.Record:
    """插入摘录。source_msg_refs 为已序列化的 JSON 字符串。"""
    return await pool.fetchrow(
        """
        INSERT INTO excerpt (tenant_id, user_id, kb_id, title, content,
                             source_session_id, source_msg_refs)
        VALUES ($1, $2, $3, $4, $5, $6, $7::jsonb)
        RETURNING id, tenant_id, user_id, kb_id, title, content,
                  source_session_id, source_msg_refs, created_at, updated_at
        """,
        tenant_id,
        user_id,
        kb_id,
        title,
        content,
        source_session_id,
        source_msg_refs,
    )


async def get(
    pool: asyncpg.Pool, *, tenant_id: str, user_id: str, excerpt_id: str
) -> asyncpg.Record | None:
    """按 id 查摘录（带 user_id 隔离：他人摘录与不存在同样返回 None → 404）。"""
    return await pool.fetchrow(
        """
        SELECT id, tenant_id, user_id, kb_id, title, content,
               source_session_id, source_msg_refs, created_at, updated_at
        FROM excerpt
        WHERE id = $1 AND tenant_id = $2 AND user_id = $3
        """,
        excerpt_id,
        tenant_id,
        user_id,
    )


async def list_page(
    pool: asyncpg.Pool,
    *,
    tenant_id: str,
    user_id: str,
    kb_id: str,
    limit: int,
    offset: int,
) -> tuple[list[asyncpg.Record], int]:
    """本人摘录分页列表（按更新时间倒序），返回 (行, 总数)。

    列表不带 content 正文（100KB 级快照不该整页拖回），只给字符数。
    """
    rows = await pool.fetch(
        """
        SELECT id, kb_id, title, source_session_id, source_msg_refs,
               length(content) AS content_chars, created_at, updated_at
        FROM excerpt
        WHERE tenant_id = $1 AND user_id = $2 AND kb_id = $3
        ORDER BY updated_at DESC
        LIMIT $4 OFFSET $5
        """,
        tenant_id,
        user_id,
        kb_id,
        limit,
        offset,
    )
    total = await pool.fetchval(
        "SELECT count(*) FROM excerpt WHERE tenant_id = $1 AND user_id = $2 AND kb_id = $3",
        tenant_id,
        user_id,
        kb_id,
    )
    return rows, total


async def update_title(
    pool: asyncpg.Pool, *, tenant_id: str, user_id: str, excerpt_id: str, title: str
) -> asyncpg.Record | None:
    """改名（唯一可改字段，快照语义）。找不到/非本人返回 None。"""
    return await pool.fetchrow(
        """
        UPDATE excerpt SET title = $4, updated_at = now()
        WHERE id = $1 AND tenant_id = $2 AND user_id = $3
        RETURNING id, tenant_id, user_id, kb_id, title, content,
                  source_session_id, source_msg_refs, created_at, updated_at
        """,
        excerpt_id,
        tenant_id,
        user_id,
        title,
    )


async def delete(
    pool: asyncpg.Pool, *, tenant_id: str, user_id: str, excerpt_id: str
) -> bool:
    """删除摘录。返回是否真的删了行（False → 调用方回 404）。"""
    tag = await pool.execute(
        "DELETE FROM excerpt WHERE id = $1 AND tenant_id = $2 AND user_id = $3",
        excerpt_id,
        tenant_id,
        user_id,
    )
    return tag == "DELETE 1"


async def count_for_user(
    pool: asyncpg.Pool, *, tenant_id: str, user_id: str
) -> int:
    """该用户全部摘录数（软上限判定，跨 kb 计数）。"""
    return await pool.fetchval(
        "SELECT count(*) FROM excerpt WHERE tenant_id = $1 AND user_id = $2",
        tenant_id,
        user_id,
    )
