"""查询业务规则：会话历史注入 + 引擎流式检索 + 回复落库。

职责边界：
- 会话历史是"业务层"能力：引擎的 conversation_history 参数吃
  [{"role","content"}] 列表，谁存、取多少、什么顺序——都是业务决策。
- 事实源分工：消息历史在业务表（conversation_message），检索事实在引擎。
  用户消息在开流前先落库（即使流挂了，"用户问过什么"是既成事实）；
  assistant 回复在流结束后落库（客户端断开时存已产出部分，保证多轮连贯）。
- 引擎调用包在 registry.busy 里：流式检索是长操作（检索+LLM 生成，
  可达分钟级），不标 busy 会被空闲淘汰中途回收实例。
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass

from lightrag import LightRAG
from lightrag.base import QueryParam

from app.logging import get_logger
from app.rag_registry import RagRegistry
from app.repos import conversation_repo

logger = get_logger(__name__)

# 整串回复的模拟打字参数：每片字符数与间隔，控制"逐字感"与总时长
_STR_CHUNK_CHARS = 12
_STR_CHUNK_DELAY_S = 0.03


@dataclass
class QueryContext:
    session_id: str
    history: list[dict[str, str]]


async def build_context(
    pool,
    *,
    tenant_id: str,
    kb_id: str,
    session_id: str | None,
) -> QueryContext:
    """确定会话标识并取最近历史。session_id 缺省时生成新会话。"""
    sid = (session_id or "").strip() or uuid.uuid4().hex
    rows = await conversation_repo.list_recent(
        pool, tenant_id=tenant_id, kb_id=kb_id, session_id=sid
    )
    history = [{"role": r["role"], "content": r["content"]} for r in rows]
    return QueryContext(session_id=sid, history=history)


async def stream_answer(
    registry: RagRegistry, rag: LightRAG, workspace: str, query: str, history: list[dict]
) -> AsyncIterator[str]:
    """引擎流式检索。生成器生命周期内持有 busy（关闭即释放）。

    引擎按返回类型区分：正常流式返回 async generator；但 query 缓存命中、
    或无上下文可构建时直接返回 str——必须兼容两种形态。
    """
    param = QueryParam(mode="mix", stream=True, conversation_history=history)
    async with registry.busy(workspace):
        result = await rag.aquery(query, param=param)
        if isinstance(result, str):
            # 缓存命中/无上下文时引擎直接返回整串：切片模拟打字吐出，
            # 避免前端 typing-dots 后一帧收到全部文本（非流式观感）
            for i in range(0, len(result), _STR_CHUNK_CHARS):
                yield result[i : i + _STR_CHUNK_CHARS]
                await asyncio.sleep(_STR_CHUNK_DELAY_S)
            return
        async for token in result:
            yield token


async def save_message(
    pool,
    *,
    tenant_id: str,
    kb_id: str,
    session_id: str,
    role: str,
    content: str,
) -> None:
    """单条消息落库。用户消息在开流前调（问过什么即成事实）；
    assistant 回复在流结束时调（断开时由路由存已产出部分）。"""
    await conversation_repo.save_message(
        pool, tenant_id=tenant_id, kb_id=kb_id, session_id=session_id,
        role=role, content=content,
    )
