"""查询异步 job 仓储（MVP6 Stage 6）。

规则：
- 单一事实来源：answer/citations 不复制进 job 表，completed 后经
  assistant_message_id 从 conversation_message 读（get() 里 LEFT JOIN）——
  与 Web 会话历史天然一致，轮询幂等返回。
- 归属过滤 tenant_id + user_id：非本人/不存在一律返回 None（调用方 404，
  不暴露存在性，与 conversation_repo 同款语义）。
- 状态机：pending → running → completed/failed。mark_completed / mark_failed
  带状态前置条件（终态不可覆盖）；mark_completed 与 assistant 落库必须同事务
  （调用方传连接进来），杜绝"completed 但消息不可见"的中间态。
- fail_stale：重启扫尾——上进程遗留的 pending/running 统一置 failed，
  防永久 running 僵尸（lifespan 启动段调用）。
- 首参命名 db 而非 pool：mark_completed/mark_failed 在 job 完成事务里与
  conversation_repo.save_message 共用同一 asyncpg.Connection（asyncpg 的
  Pool 与 Connection 暴露相同的 execute/fetch 接口，两种形态都可用）。
"""

from __future__ import annotations

import asyncpg

_STALE_ERROR = "服务重启，任务中断"


async def create(
    pool: asyncpg.Pool,
    *,
    tenant_id: str,
    user_id: str,
    kb_id: str,
    conversation_id: str,
) -> str:
    """建 job 行（pending）。返回 job_id。"""
    row = await pool.fetchrow(
        """
        INSERT INTO query_job (tenant_id, user_id, kb_id, conversation_id)
        VALUES ($1, $2, $3, $4::uuid)
        RETURNING id
        """,
        tenant_id,
        user_id,
        kb_id,
        conversation_id,
    )
    return str(row["id"])


async def get(
    db: asyncpg.Pool | asyncpg.Connection,
    *,
    tenant_id: str,
    user_id: str,
    job_id: str,
) -> asyncpg.Record | None:
    """job 行 + completed 时的结果正文（LEFT JOIN 消息表）。

    非本人/不存在 → None（调用方 404）。answer/citations 仅在 completed 且
    assistant_message_id 已回填时非空（同事务落库保证两者原子可见）。
    """
    return await db.fetchrow(
        """
        SELECT j.id, j.status, j.conversation_id, j.error, j.assistant_message_id,
               m.content AS answer, m.citations
        FROM query_job j
        LEFT JOIN conversation_message m ON m.id = j.assistant_message_id
        WHERE j.id = $1::uuid AND j.tenant_id = $2 AND j.user_id = $3
        """,
        job_id,
        tenant_id,
        user_id,
    )


async def mark_running(db: asyncpg.Pool | asyncpg.Connection, *, job_id: str) -> None:
    """pending → running（started_at 记账；终态行不回退）。"""
    await db.execute(
        """
        UPDATE query_job SET status = 'running', started_at = now()
        WHERE id = $1::uuid AND status = 'pending'
        """,
        job_id,
    )


async def mark_completed(
    db: asyncpg.Pool | asyncpg.Connection,
    *,
    job_id: str,
    assistant_message_id: str | None,
) -> None:
    """→ completed 并回填 assistant_message_id（与消息落库同一事务内调用）。"""
    await db.execute(
        """
        UPDATE query_job
        SET status = 'completed',
            assistant_message_id = $2::uuid,
            finished_at = now()
        WHERE id = $1::uuid AND status IN ('pending', 'running')
        """,
        job_id,
        assistant_message_id,
    )


async def mark_failed(
    db: asyncpg.Pool | asyncpg.Connection,
    *,
    job_id: str,
    error: str,
) -> None:
    """→ failed（error 文案面向客户端可回显）。终态行不可覆盖。"""
    await db.execute(
        """
        UPDATE query_job
        SET status = 'failed', error = $2, finished_at = now()
        WHERE id = $1::uuid AND status IN ('pending', 'running')
        """,
        job_id,
        error,
    )


async def fail_stale(pool: asyncpg.Pool) -> int:
    """重启扫尾（lifespan 启动段）：pending/running 统一置 failed。

    后台任务随进程消失，重启后永远不会推进——不留僵尸，轮询方拿到明确终态。
    返回受影响行数（日志用）。"""
    rows = await pool.fetch(
        """
        UPDATE query_job
        SET status = 'failed', error = $1, finished_at = now()
        WHERE status IN ('pending', 'running')
        RETURNING id
        """,
        _STALE_ERROR,
    )
    return len(rows)
