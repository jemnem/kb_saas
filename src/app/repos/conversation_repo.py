"""会话消息仓储：多轮对话历史的持久化读写。"""

from __future__ import annotations

import asyncpg

_HISTORY_LIMIT = 10  # 注入上下文的最近消息条数（5 轮问答）


async def save_message(
    pool: asyncpg.Pool,
    *,
    tenant_id: str,
    kb_id: str,
    session_id: str,
    role: str,
    content: str,
) -> None:
    await pool.execute(
        """
        INSERT INTO conversation_message (tenant_id, kb_id, session_id, role, content)
        VALUES ($1, $2, $3, $4, $5)
        """,
        tenant_id,
        kb_id,
        session_id,
        role,
        content,
    )


async def list_recent(
    pool: asyncpg.Pool, *, tenant_id: str, kb_id: str, session_id: str
) -> list[asyncpg.Record]:
    """取该会话最近若干条消息（时间正序返回，供直接拼 conversation_history）。"""
    return await pool.fetch(
        """
        SELECT role, content FROM (
            SELECT role, content, created_at
            FROM conversation_message
            WHERE tenant_id = $1 AND kb_id = $2 AND session_id = $3
            ORDER BY created_at DESC
            LIMIT $4
        ) recent
        ORDER BY created_at ASC
        """,
        tenant_id,
        kb_id,
        session_id,
        _HISTORY_LIMIT,
    )
