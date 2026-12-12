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

# citations 卡片字段截断：snippet/描述塞太多会撑爆 SSE 与 JSONB 快照
_SNIPPET_CHARS = 600
_DESC_CHARS = 400


def _clip(text: str | None, limit: int) -> str:
    return (text or "")[:limit]


def build_citations(data: dict) -> dict | None:
    """从 aquery_data 检索结果组装材料级 citations（引用展示块 = 答案依据块）。

    引擎保证该数组与最终渲染进 prompt 的 context 同序（冒烟已验证），
    因此前端展示的来源就是回答的真实依据，无需任何近似匹配。
    """
    payload = (data or {}).get("data") or {}
    chunks = [
        {
            "chunk_id": c.get("chunk_id", ""),
            "reference_id": c.get("reference_id", ""),
            "file_path": c.get("file_path", "unknown_source"),
            "snippet": _clip(c.get("content"), _SNIPPET_CHARS),
        }
        for c in payload.get("chunks") or []
    ]
    entities = [
        {
            "entity_name": e.get("entity_name", ""),
            "entity_type": e.get("entity_type", ""),
            "description": _clip(e.get("description"), _DESC_CHARS),
            "file_path": e.get("file_path", ""),
        }
        for e in payload.get("entities") or []
    ]
    relationships = [
        {
            "src_id": r.get("src_id", ""),
            "tgt_id": r.get("tgt_id", ""),
            "keywords": r.get("keywords", ""),
            "description": _clip(r.get("description"), _DESC_CHARS),
            "file_path": r.get("file_path", ""),
        }
        for r in payload.get("relationships") or []
    ]
    if not (chunks or entities or relationships):
        return None
    return {"chunks": chunks, "entities": entities, "relationships": relationships}


async def retrieve_citations(
    rag: LightRAG, registry: RagRegistry, workspace: str, query: str
) -> tuple[dict | None, list[str], list[str]]:
    """两段式第一段：aquery_data 检索。返回 (citations, hl_keywords, ll_keywords)。

    citations 为 None 表示无检索数据（空库/检索失败）——第二段不预置关键词，
    让引擎自行抽取（此时回答走 fallback，同样无引用）。keywords 复用可跳过
    第二段的关键词抽取 LLM 调用（冒烟验证：预置非空即跳过）。
    """
    async with registry.busy(workspace):
        data = await rag.aquery_data(query, param=QueryParam(mode="mix"))
    citations = build_citations(data)
    kws = (data or {}).get("metadata") or {}
    kws = kws.get("keywords") or {}
    hl = [k for k in (kws.get("high_level") or []) if k]
    ll = [k for k in (kws.get("low_level") or []) if k]
    return citations, hl, ll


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
    registry: RagRegistry,
    rag: LightRAG,
    workspace: str,
    query: str,
    history: list[dict],
    *,
    hl_keywords: list[str] | None = None,
    ll_keywords: list[str] | None = None,
) -> AsyncIterator[str]:
    """引擎流式检索（两段式第二段）。生成器生命周期内持有 busy（关闭即释放）。

    预置第一段返回的 keywords 可跳过关键词抽取 LLM 调用——引用与回答
    基于同一份检索结果，精确对齐。引擎按返回类型区分：正常流式返回
    async generator；但 query 缓存命中、或无上下文可构建时直接返回
    str——必须兼容两种形态。
    """
    param = QueryParam(
        mode="mix",
        stream=True,
        conversation_history=history,
        hl_keywords=list(hl_keywords or []),
        ll_keywords=list(ll_keywords or []),
    )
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
    citations: dict | None = None,
) -> None:
    """单条消息落库。用户消息在开流前调（问过什么即成事实）；
    assistant 回复在流结束时调（断开时由路由存已产出部分）。
    citations 仅 assistant 携带：材料级溯源快照，回放不重查引擎。"""
    await conversation_repo.save_message(
        pool, tenant_id=tenant_id, kb_id=kb_id, session_id=session_id,
        role=role, content=content, citations=citations,
    )
