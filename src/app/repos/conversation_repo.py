"""会话仓储（MVP3 功能一）：会话实体化 + 消息持久化。

规则（MVP3 设计方案 §1）：
- 会话是真实存储行（conversation_session），归属创建它的用户——任何查询
  都必须带 tenant_id + user_id 过滤，非本人/不存在一律按不存在处理（None → 404）；
- session_id 即 conversation_session.id（UUID），前端字段名不变；
- 标题三态：初始「新会话」→ 首条提问自动取前 30 字（title_custom=false）
  → 用户改名（title_custom=true）。自动标题只发生在保存用户消息时且
  用户未手动改过名；改名不更新 updated_at（排序按最近活跃，改名不顶前）；
- 每次保存消息更新 updated_at（会话列表按它倒序 = 最近活跃在前）。
"""

from __future__ import annotations

import json
import uuid as uuid_mod

import asyncpg

_HISTORY_LIMIT = 10  # 注入上下文的最近消息条数（5 轮问答）
_SESSION_LIST_LIMIT = 50  # 会话列表上限（最近活跃在前）
_AUTO_TITLE_LEN = 30  # 首条提问自动标题截取长度


def _uuid_or_none(session_id: str | None) -> str | None:
    """session_id 即会话表 UUID 主键——格式非法按不存在处理（防 DataError 500）。"""
    if not session_id:
        return None
    try:
        return str(uuid_mod.UUID(session_id))
    except ValueError:
        return None


async def ensure_session(
    pool: asyncpg.Pool,
    *,
    tenant_id: str,
    user_id: str,
    kb_id: str,
    session_id: str | None,
) -> str | None:
    """确定会话 id：缺省时创建新会话行（第一次提问即登记）；已给 id 时校验归属。

    返回 conversation_session.id；给的 session_id 不存在/非本人/不属于该 kb
    一律返回 None（调用方 404，不悄悄新建）。
    """
    if not session_id:
        row = await pool.fetchrow(
            """
            INSERT INTO conversation_session (tenant_id, user_id, kb_id)
            VALUES ($1, $2, $3)
            RETURNING id
            """,
            tenant_id,
            user_id,
            kb_id,
        )
        return str(row["id"])
    sid = _uuid_or_none(session_id)
    if sid is None:
        return None
    row = await pool.fetchrow(
        """
        SELECT id FROM conversation_session
        WHERE id = $1::uuid AND tenant_id = $2 AND user_id = $3 AND kb_id = $4
        """,
        sid,
        tenant_id,
        user_id,
        kb_id,
    )
    return str(row["id"]) if row else None


async def save_message(
    db: asyncpg.Pool | asyncpg.Connection,
    *,
    conversation_id: str,
    role: str,
    content: str,
    citations: dict | None = None,
) -> str | None:
    """单条消息落库 + 会话活跃时间更新 + 自动标题。

    citations：AI 回复的溯源材料快照（MVP3 功能三），与正文同一次落库；
    user 消息/直答无材料 → None。
    自动标题只对用户消息生效：title_custom=false 且仍是「新会话」时，
    取提问前 30 字。单条 SQL 完成"插消息 + 更新会话"，无竞态窗口。

    首参 pool 或 Connection 均可（MVP6 Stage 6）：query job 的完成路径
    传入事务内连接，使 assistant 落库与 mark_completed 原子同批。
    返回新消息 id（会话行缺失时 UPDATE 零行 → None，消息行仍已插入）。
    """
    message_id = await db.fetchval(
        """
        WITH ins AS (
            INSERT INTO conversation_message (conversation_id, role, content, citations)
            VALUES ($1, $2, $3, $4::jsonb)
            RETURNING id
        )
        UPDATE conversation_session s
        SET updated_at = now(),
            title = CASE
                WHEN $2 = 'user' AND NOT s.title_custom AND s.title = '新会话'
                    THEN left($3, $5)
                ELSE s.title
            END
        FROM ins
        WHERE s.id = $1::uuid
        RETURNING ins.id AS message_id
        """,
        conversation_id,
        role,
        content,
        json.dumps(citations, ensure_ascii=False) if citations is not None else None,
        _AUTO_TITLE_LEN,
    )
    return str(message_id) if message_id is not None else None


async def list_recent(
    pool: asyncpg.Pool,
    *,
    conversation_id: str,
    limit: int = _HISTORY_LIMIT,
) -> list[asyncpg.Record]:
    """取该会话最近若干条消息（时间正序返回，供直接拼 conversation_history）。

    limit 参数化（MVP2 history_turns）：注入条数由调用方决定，默认 10 条
    （5 轮）与 MVP1 固定行为一致。"""
    return await pool.fetch(
        """
        SELECT role, content FROM (
            SELECT role, content, created_at
            FROM conversation_message
            WHERE conversation_id = $1::uuid
            ORDER BY created_at DESC
            LIMIT $2
        ) recent
        ORDER BY created_at ASC
        """,
        conversation_id,
        limit,
    )


async def list_sessions(
    pool: asyncpg.Pool,
    *,
    tenant_id: str,
    user_id: str,
    kb_id: str,
    limit: int = _SESSION_LIST_LIMIT,
) -> list[asyncpg.Record]:
    """本人的会话列表（按最近活跃倒序）。标题取会话表（MVP3 起
    不再聚合首条用户消息——自定义标题与自动标题都已落库）。"""
    return await pool.fetch(
        """
        SELECT
            s.id AS session_id,
            s.title,
            s.title_custom AS custom_title,
            COUNT(m.id) AS msg_count,
            s.updated_at AS last_active_at
        FROM conversation_session s
        LEFT JOIN conversation_message m ON m.conversation_id = s.id
        WHERE s.tenant_id = $1 AND s.user_id = $2 AND s.kb_id = $3
        GROUP BY s.id
        ORDER BY s.updated_at DESC
        LIMIT $4
        """,
        tenant_id,
        user_id,
        kb_id,
        limit,
    )


async def rename_session(
    pool: asyncpg.Pool,
    *,
    tenant_id: str,
    user_id: str,
    kb_id: str,
    session_id: str,
    title: str,
) -> asyncpg.Record | None:
    """改名：title_custom 置真（此后不再被自动标题覆盖）。

    刻意不更新 updated_at——改名不应把会话顶到列表最前。
    返回更新后的会话行；非本人/不存在返回 None（调用方 404）。
    """
    sid = _uuid_or_none(session_id)
    if sid is None:
        return None
    return await pool.fetchrow(
        """
        UPDATE conversation_session
        SET title = $5, title_custom = TRUE
        WHERE id = $4::uuid AND tenant_id = $1 AND user_id = $2 AND kb_id = $3
        RETURNING id, title, title_custom
        """,
        tenant_id,
        user_id,
        kb_id,
        sid,
        title,
    )


async def delete_session(
    pool: asyncpg.Pool,
    *,
    tenant_id: str,
    user_id: str,
    kb_id: str,
    session_id: str,
) -> bool:
    """删除会话（消息外键级联清除）。返回是否真的删了行（False → 404）。"""
    sid = _uuid_or_none(session_id)
    if sid is None:
        return False
    tag = await pool.execute(
        """
        DELETE FROM conversation_session
        WHERE id = $4::uuid AND tenant_id = $1 AND user_id = $2 AND kb_id = $3
        """,
        tenant_id,
        user_id,
        kb_id,
        sid,
    )
    return tag == "DELETE 1"


async def get_session_title(
    pool: asyncpg.Pool,
    *,
    tenant_id: str,
    user_id: str,
    session_id: str,
) -> str | None:
    """来源会话标题（摘录详情用）。会话已删除/非本人 → None → 前端显示
    "来源会话已删除"（D5：摘录保留，会话删除只影响来源标注）。"""
    sid = _uuid_or_none(session_id)
    if sid is None:
        return None
    return await pool.fetchval(
        """
        SELECT title FROM conversation_session
        WHERE id = $3::uuid AND tenant_id = $1 AND user_id = $2
        """,
        tenant_id,
        user_id,
        sid,
    )


async def get_session_titles(
    pool: asyncpg.Pool,
    *,
    tenant_id: str,
    user_id: str,
    session_ids: list[str],
) -> dict[str, str]:
    """批量取来源会话标题（列表页免 N+1）。查不到的 id 不在返回 dict 中。"""
    if not session_ids:
        return {}
    rows = await pool.fetch(
        """
        SELECT id, title FROM conversation_session
        WHERE id = ANY($3::uuid[]) AND tenant_id = $1 AND user_id = $2
        """,
        tenant_id,
        user_id,
        session_ids,
    )
    return {str(r["id"]): r["title"] for r in rows}


async def list_messages(
    pool: asyncpg.Pool,
    *,
    conversation_id: str,
    limit: int = 200,
) -> list[asyncpg.Record]:
    """单会话全量消息（时间正序），供前端恢复历史与摘录回读。

    会话归属校验在调用方完成（ensure_session / get_session_title 同款
    tenant+user 过滤）——本函数只按 conversation_id 取消息。
    citations 读回是 JSONB str（asyncpg 默认行为），解析交给调用方。"""
    return await pool.fetch(
        """
        SELECT role, content, citations, created_at
        FROM conversation_message
        WHERE conversation_id = $1::uuid
        ORDER BY created_at ASC
        LIMIT $2
        """,
        conversation_id,
        limit,
    )
