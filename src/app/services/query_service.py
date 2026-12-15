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
from collections.abc import AsyncIterator
from dataclasses import dataclass

from lightrag import LightRAG
from lightrag.base import QueryParam

from app.errors import NotFoundError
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


@dataclass(frozen=True)
class QueryOptions:
    """单次问答的用户配置（MVP2 功能三）。全部 Optional，None = 引擎现值。

    进阶层字段收「档位标识 | 范围内整数」双形态（UX v2：档位 = 快速选择，
    自定义数值 = 兜底自由度），范围校验收在 QueryIn 入口层；
    数值映射与范围定义见下方档位常量。前端镜像 src/web/src/api/queryConfig.ts
    ——两处为同源契约，改动必须同步。
    """

    mode: str | None = None                # mix/global/local/hybrid/naive/bypass
    response_type: str | None = None       # Multiple Paragraphs/Bullet Points/Single Paragraph
    user_prompt: str | None = None         # ≤500 字（模型层已限长）
    top_k: str | int | None = None         # 档位 narrow/standard/wide 或 10–200 整数
    chunk_top_k: str | int | None = None   # 档位 few/standard/many 或 1–50 整数
    max_total_tokens: str | int | None = None  # 档位 lean/balanced/rich 或 1000–30000 整数


# ---------- 档位↔数值映射（MVP2 §3.2 定稿，前后端共用同一份语义） ----------
TOP_K_GEARS = {"narrow": 30, "standard": 60, "wide": 100}
CHUNK_TOP_K_GEARS = {"few": 6, "standard": 12, "many": 24}
BUDGET_GEARS = {"lean": 3000, "balanced": None, "rich": 8000}  # balanced = 引擎默认

# 引擎 1.5.8 现值（QueryParam dataclass 默认），图谱配比随预算档位按比例派生
_ENGINE_DEFAULT_TOTAL_TOKENS = 30000
_ENGINE_DEFAULT_ENTITY_TOKENS = 6000
_ENGINE_DEFAULT_RELATION_TOKENS = 8000

# 常用层默认值：缺省时不改任何行为（缺省全等回归的基准）
DEFAULT_MODE = "mix"
DEFAULT_RESPONSE_TYPE = "Multiple Paragraphs"
DEFAULT_HISTORY_TURNS = 5  # 与 MVP1 固定注入 10 条（5 轮）等价


def _resolve(v: str | int | None, gears: dict[str, int | None]) -> int | None:
    """档位标识 → 映射值；自定义整数原样透传（范围校验已在入口层完成）。"""
    if v is None:
        return None
    if isinstance(v, str):
        return gears[v]
    return int(v)


def build_query_param(opts: QueryOptions | None, history: list[dict[str, str]]) -> QueryParam:
    """由用户配置组装引擎 QueryParam。缺省字段一律维持引擎现值。

    bypass（直答）显式短路：无检索过程，top_k/chunk_top_k/预算档位全部无效，
    不能传给引擎（不是报错就是误导）。
    """
    mode = opts.mode if (opts and opts.mode) else DEFAULT_MODE
    param = QueryParam(mode=mode, stream=True, conversation_history=history)
    if opts is None:
        return param
    if opts.response_type:
        param.response_type = opts.response_type
    if opts.user_prompt:
        param.user_prompt = opts.user_prompt
    if mode == "bypass":
        return param
    if opts.top_k is not None:
        param.top_k = _resolve(opts.top_k, TOP_K_GEARS)
    if opts.chunk_top_k is not None:
        param.chunk_top_k = _resolve(opts.chunk_top_k, CHUNK_TOP_K_GEARS)
    if opts.max_total_tokens is not None:
        budget = _resolve(opts.max_total_tokens, BUDGET_GEARS)
        if budget is not None:
            param.max_total_tokens = budget
            scale = budget / _ENGINE_DEFAULT_TOTAL_TOKENS
            param.max_entity_tokens = int(_ENGINE_DEFAULT_ENTITY_TOKENS * scale)
            param.max_relation_tokens = int(_ENGINE_DEFAULT_RELATION_TOKENS * scale)
    return param


async def build_context(
    pool,
    *,
    tenant_id: str,
    user_id: str,
    kb_id: str,
    session_id: str | None,
    history_turns: int = DEFAULT_HISTORY_TURNS,
) -> QueryContext:
    """确定会话并取历史（MVP3 会话实体化）。

    session_id 缺省 → 登记新会话行（第一次提问即建会话）；已给 id 时校验
    归属本人，非本人/不存在返回 None → NotFoundError（404，不再悄悄接受
    任意串）。history_turns 参数化注入轮数（0 = 无记忆单轮问答）。
    """
    sid = await conversation_repo.ensure_session(
        pool, tenant_id=tenant_id, user_id=user_id, kb_id=kb_id, session_id=session_id
    )
    if sid is None:
        raise NotFoundError("会话不存在")
    rows = await conversation_repo.list_recent(
        pool, conversation_id=sid, limit=history_turns * 2
    )
    history = [{"role": r["role"], "content": r["content"]} for r in rows]
    return QueryContext(session_id=sid, history=history)


async def stream_answer(
    registry: RagRegistry,
    rag: LightRAG,
    workspace: str,
    query: str,
    param: QueryParam,
) -> AsyncIterator[str]:
    """引擎流式检索（param 由调用方构建——两段式时第二段带预置关键词）。
    生成器生命周期内持有 busy（关闭即释放）。

    引擎按返回类型区分：正常流式返回 async generator；但 query 缓存命中、
    或无上下文可构建时直接返回 str——必须兼容两种形态。
    """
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


# ---------- 溯源材料（MVP3 功能三：两段式，第二段预置关键词零额外抽取） ----------

_SNIPPET_MAX = 600  # citations.chunk.snippet 上限
_CIT_DESC_MAX = 400  # citations 实体/关系描述上限


def _trim(text, limit: int) -> str:
    return str(text or "")[:limit]


def build_citations(raw: dict) -> dict | None:
    """引擎 aquery_data 返回 → citations 契约结构。无任何材料返回 None。

    引擎 1.5.8 返回 {status, data:{entities,relationships,chunks}, metadata}；
    chunks 无独立标题字段（headings 在本引擎不可得，契约只保 file_path+snippet）。
    """
    data = (raw or {}).get("data") or {}
    chunks = data.get("chunks") or []
    entities = data.get("entities") or []
    relationships = data.get("relationships") or []
    if not (chunks or entities or relationships):
        return None

    def f(obj, key, default=None):
        if isinstance(obj, dict):
            return obj.get(key, default)
        return getattr(obj, key, default)

    return {
        "chunks": [
            {
                "chunk_id": f(c, "chunk_id") or "",
                "file_path": f(c, "file_path") or "",
                "snippet": _trim(f(c, "content"), _SNIPPET_MAX),
            }
            for c in chunks
        ],
        "entities": [
            {
                "entity_name": f(e, "entity_name") or "",
                "entity_type": f(e, "entity_type") or "unknown",
                "description": _trim(f(e, "description"), _CIT_DESC_MAX),
                "source_id": f(e, "source_id") or "",
            }
            for e in entities
        ],
        "relationships": [
            {
                "src": f(r, "src_id") or "",
                "tgt": f(r, "tgt_id") or "",
                "keywords": f(r, "keywords") or "",
                "description": _trim(f(r, "description"), _CIT_DESC_MAX),
                "source_id": f(r, "source_id") or "",
            }
            for r in relationships
        ],
    }


async def retrieve_citations(
    registry: RagRegistry,
    rag: LightRAG,
    workspace: str,
    query: str,
    history: list[dict],
    opts: QueryOptions | None = None,
) -> tuple[dict | None, QueryParam]:
    """两段式第一段：只检索不生成（aquery_data）。

    返回 (citations, 预置了关键词的 param)：第二段用该 param 生成即可跳过
    关键词抽取——两段共一次 LLM 抽取，零额外成本（集成测试断言此预置）。
    bypass（直答）无检索过程：返回 (None, 原样 param)。
    检索失败按业务决定不阻断回答：返回 (None, 原样 param)，第二段自己抽取。
    """
    param = build_query_param(opts, history)
    if param.mode == "bypass":
        return None, param
    try:
        async with registry.busy(workspace):
            raw = await rag.aquery_data(query, param=param)
        citations = build_citations(raw if isinstance(raw, dict) else {})
        if citations is None:
            return None, param
        # 关键词预置：aquery_data 的 metadata 带本次抽取结果，回填 param
        keywords = ((raw.get("metadata") or {}).get("keywords")) or {}
        hl = keywords.get("high_level") or []
        ll = keywords.get("low_level") or []
        if hl or ll:
            param.hl_keywords = list(hl)
            param.ll_keywords = list(ll)
        return citations, param
    except Exception:
        logger.exception("溯源材料检索失败，回答不带 citations", extra={"workspace": workspace})
        return None, param


async def collect_answer(
    registry: RagRegistry,
    rag: LightRAG,
    workspace: str,
    query: str,
    history: list[dict],
    opts: QueryOptions | None = None,
) -> tuple[str, dict | None]:
    """非流式聚合（MVP6 Stage 4 MCP kb_query 用，D3）：两段式管线全量聚合。

    复用既有 retrieve_citations（第一段）+ stream_answer（第二段），不复制
    管线逻辑；同步等待全量文本——桌面 Agent 工具超时约 60s，长文生成由
    工具描述注明耗时预期。
    """
    citations, param = await retrieve_citations(registry, rag, workspace, query, history, opts)
    parts: list[str] = []
    async for token in stream_answer(registry, rag, workspace, query, param):
        parts.append(token)
    return "".join(parts), citations


async def save_message(
    pool,
    *,
    conversation_id: str,
    role: str,
    content: str,
    citations: dict | None = None,
) -> None:
    """单条消息落库。用户消息在开流前调（问过什么即成事实）；
    assistant 回复在流结束时调（断开时由路由存已产出部分），citations
    与正文同一次保存。服务层仅透传——签名与 conversation_repo.save_message
    同步改（踩坑位）。"""
    await conversation_repo.save_message(
        pool, conversation_id=conversation_id, role=role, content=content,
        citations=citations,
    )
