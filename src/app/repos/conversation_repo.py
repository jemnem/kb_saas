"""会话消息仓储：多轮对话历史的持久化读写。"""

from __future__ import annotations

import json

import asyncpg

_HISTORY_LIMIT = 10  # 注入上下文的最近消息条数（5 轮问答）
_SESSION_LIST_LIMIT = 50  # 会话列表上限（最近活跃在前）


async def save_message(
    pool: asyncpg.Pool,
    *,
    tenant_id: str,
    kb_id: str,
    session_id: str,
    role: str,
    content: str,
    citations: dict | None = None,
) -> None:
    await pool.execute(
        """
        INSERT INTO conversation_message (tenant_id, kb_id, session_id, role, content, citations)
        VALUES ($1, $2, $3, $4, $5, $6)
        """,
        tenant_id,
        kb_id,
        session_id,
        role,
        content,
        json.dumps(citations, ensure_ascii=False) if citations else None,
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


async def list_sessions(
    pool: asyncpg.Pool,
    *,
    tenant_id: str,
    kb_id: str,
    limit: int = _SESSION_LIST_LIMIT,
) -> list[asyncpg.Record]:
    """会话列表：首条用户消息作标题，按最近活跃倒序。"""
    return await pool.fetch(
        """
        SELECT
            s.session_id,
            t.title,
            s.msg_count,
            s.last_active_at
        FROM (
            SELECT session_id,
                   COUNT(*) AS msg_count,
                   MAX(created_at) AS last_active_at
            FROM conversation_message
            WHERE tenant_id = $1 AND kb_id = $2
            GROUP BY session_id
        ) s
        JOIN LATERAL (
            SELECT content AS title
            FROM conversation_message m
            WHERE m.tenant_id = $1 AND m.kb_id = $2
              AND m.session_id = s.session_id AND m.role = 'user'
            ORDER BY created_at ASC
            LIMIT 1
        ) t ON TRUE
        ORDER BY s.last_active_at DESC
        LIMIT $3
        """,
        tenant_id,
        kb_id,
        limit,
    )


async def list_messages(
    pool: asyncpg.Pool,
    *,
    tenant_id: str,
    kb_id: str,
    session_id: str,
    limit: int = 200,
) -> list[asyncpg.Record]:
    """单会话全量消息（时间正序），供前端恢复历史。"""
    return await pool.fetch(
        """
        SELECT role, content, citations, created_at
        FROM conversation_message
        WHERE tenant_id = $1 AND kb_id = $2 AND session_id = $3
        ORDER BY created_at ASC
        LIMIT $4
        """,
        tenant_id,
        kb_id,
        session_id,
        limit,
    )
