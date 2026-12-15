"""查询路由：SSE 流式问答 + 会话管理（MVP3 功能一）。

SSE 事件约定（data 均为单行 JSON）：
  meta      → {"session_id": "..."}          流的第一条事件，客户端凭它续会话
  citations → {chunks/entities/relationships} 检索到的溯源材料（MVP3 功能三；
               meta 之后、首个 token 之前；bypass/无材料时不发）
  token     → {"content": "..."}             增量文本
  done      → {"session_id": "..."}          正常结束
  error     → {"message": "..."}             流中失败（HTTP 头已发出，只能用事件告知）

时序与落库：开流先发 meta，然后存用户消息 → 两段式（第一段 aquery_data 取
材料并发 citations，第二段带预置关键词生成）→ 逐段转发 token → finally 存
assistant + citations 快照（客户端断开也存已产出部分，正文与材料同批落库）。
错误路径发 error 事件。

会话（MVP3）：session_id 即 conversation_session.id，归属创建它的用户；
提问带不存在/非本人的 session_id → 404；改名/删除接口按用户隔离。

PAT scope 贯通（MVP6 Stage 3）：写端点统一挂 require_scope_write，只读 PAT
403 INSUFFICIENT_SCOPE。本模块写端点清单（Stage 4 MCP 层复用同一判断）：
PATCH /kb/{kb_id}/sessions/{session_id}（改名）、DELETE /kb/{kb_id}/sessions/{session_id}
（删会话）。POST /kb/{kb_id}/query 属查询类（问答）不挂——只读 PAT 可提问。
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from typing import Literal

from fastapi import APIRouter, Depends
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.auth.deps import CurrentUser, TenantScope, require_scope_write, tenant_workspace
from app.database import get_pool
from app.deps import get_registry
from app.config import settings
from app.errors import BadRequestError, NotFoundError, err_responses
from app.logging import get_logger
from app.rag_registry import RagRegistry
from app.ratelimit import enforce_rate_limit
from app.repos import conversation_repo
from app.services import query_service, quota_service

logger = get_logger(__name__)

router = APIRouter(prefix="/kb", tags=["query"])

_MAX_QUERY_LEN = 2000

# 数值自定义范围（MVP2 UX v2：档位保留为快速选择，范围内任意整数放行，越界 422）
_TOP_K_RANGE = (10, 200)
_CHUNK_TOP_K_RANGE = (1, 50)
_MAX_TOTAL_TOKENS_RANGE = (1000, 30000)
_HISTORY_TURNS_RANGE = (0, 20)


class QueryIn(BaseModel):
    """问答请求体（MVP2 扩展为完整参数模型；UX v2 数值自定义）。

    全部配置字段 Optional；None = 缺省维持现值（缺省全等回归的契约基础）。
    数值型字段收「档位标识 | 范围内整数」两种形态（档位是快速选择，自定义
    数值是兜底自由度），范围校验在此入口层做（越界 422）；枚举型字段
    （mode/response_type）保持纯 Literal。用户配置仅作用单次请求。
    """

    query: str = Field(min_length=1, max_length=_MAX_QUERY_LEN)
    session_id: str | None = Field(default=None, max_length=64)
    # ---- 常用层（MVP2 §3.1）----
    mode: Literal["mix", "global", "local", "hybrid", "naive", "bypass"] | None = None
    response_type: (
        Literal["Multiple Paragraphs", "Bullet Points", "Single Paragraph"] | None
    ) = None
    user_prompt: str | None = Field(default=None, max_length=500)
    history_turns: int | None = None
    # ---- 进阶层（MVP2 §3.2；rerank 走全局配置不进单请求契约）----
    top_k: str | int | None = None
    chunk_top_k: str | int | None = None
    max_total_tokens: str | int | None = None

    @field_validator("history_turns")
    @classmethod
    def _history_turns(cls, v: int | None) -> int | None:
        if v is None:
            return v
        if not _HISTORY_TURNS_RANGE[0] <= v <= _HISTORY_TURNS_RANGE[1]:
            raise ValueError(f"history_turns 取值范围 {_HISTORY_TURNS_RANGE[0]}–{_HISTORY_TURNS_RANGE[1]}")
        return v

    @field_validator("top_k")
    @classmethod
    def _top_k(cls, v: str | int | None) -> str | int | None:
        if v is None:
            return v
        if isinstance(v, str):
            if v not in query_service.TOP_K_GEARS:
                raise ValueError(f"top_k 档位须为 {'/'.join(query_service.TOP_K_GEARS)} 或 {_TOP_K_RANGE[0]}–{_TOP_K_RANGE[1]} 的整数")
        elif not _TOP_K_RANGE[0] <= v <= _TOP_K_RANGE[1]:
            raise ValueError(f"top_k 自定义取值范围 {_TOP_K_RANGE[0]}–{_TOP_K_RANGE[1]}")
        return v

    @field_validator("chunk_top_k")
    @classmethod
    def _chunk_top_k(cls, v: str | int | None) -> str | int | None:
        if v is None:
            return v
        if isinstance(v, str):
            if v not in query_service.CHUNK_TOP_K_GEARS:
                raise ValueError(f"chunk_top_k 档位须为 {'/'.join(query_service.CHUNK_TOP_K_GEARS)} 或 {_CHUNK_TOP_K_RANGE[0]}–{_CHUNK_TOP_K_RANGE[1]} 的整数")
        elif not _CHUNK_TOP_K_RANGE[0] <= v <= _CHUNK_TOP_K_RANGE[1]:
            raise ValueError(f"chunk_top_k 自定义取值范围 {_CHUNK_TOP_K_RANGE[0]}–{_CHUNK_TOP_K_RANGE[1]}")
        return v

    @field_validator("max_total_tokens")
    @classmethod
    def _max_total_tokens(cls, v: str | int | None) -> str | int | None:
        if v is None:
            return v
        if isinstance(v, str):
            if v not in query_service.BUDGET_GEARS:
                raise ValueError(f"max_total_tokens 档位须为 {'/'.join(query_service.BUDGET_GEARS)} 或 {_MAX_TOTAL_TOKENS_RANGE[0]}–{_MAX_TOTAL_TOKENS_RANGE[1]} 的整数")
        elif not _MAX_TOTAL_TOKENS_RANGE[0] <= v <= _MAX_TOTAL_TOKENS_RANGE[1]:
            raise ValueError(f"max_total_tokens 自定义取值范围 {_MAX_TOTAL_TOKENS_RANGE[0]}–{_MAX_TOTAL_TOKENS_RANGE[1]}")
        return v


def _sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


class SessionRenameIn(BaseModel):
    """会话改名请求体（标题规则：去首尾空格后 1–50 字，空白不保存）。"""

    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1, max_length=50)


@router.post("/{kb_id}/query", responses=err_responses(400, 401, 403, 404, 422, 429))
async def query_kb(
    body: QueryIn,
    scope: TenantScope = Depends(tenant_workspace),
    registry: RagRegistry = Depends(get_registry),
) -> StreamingResponse:
    """问答（SSE 流）。带该会话最近 5 轮历史注入引擎。"""
    if not body.query.strip():
        raise BadRequestError("查询内容不能为空")

    # 网关侧防线：先限突发（429）——挡在一切花费之前
    await enforce_rate_limit(
        get_pool(),
        scope.user.tenant_id,
        "query",
        per_minute=settings.rate_limit_query_per_minute,
    )

    # 会话实体化（MVP3）：缺省登记新会话行；给的 id 非本人/不存在 → 404。
    # 刻意放在配额扣减之前：参数级错误（404/422）不应烧掉一次配额
    ctx = await query_service.build_context(
        get_pool(),
        tenant_id=scope.user.tenant_id,
        user_id=scope.user.id,
        kb_id=scope.kb_id,
        session_id=body.session_id,
        history_turns=body.history_turns
        if body.history_turns is not None
        else query_service.DEFAULT_HISTORY_TURNS,
    )

    # 日配额（429）——挡在 LLM 花费之前
    await quota_service.check_and_consume(
        get_pool(), tenant_id=scope.user.tenant_id, user_id=scope.user.id, kind="query"
    )
    opts = query_service.QueryOptions(
        mode=body.mode,
        response_type=body.response_type,
        user_prompt=body.user_prompt,
        top_k=body.top_k,
        chunk_top_k=body.chunk_top_k,
        max_total_tokens=body.max_total_tokens,
    )

    async def event_stream() -> AsyncIterator[str]:
        yield _sse("meta", {"session_id": ctx.session_id})
        await query_service.save_message(
            get_pool(), conversation_id=ctx.session_id, role="user", content=body.query,
        )
        answer_parts: list[str] = []
        citations: dict | None = None  # 预初始化：registry.get 先抛时 except 分支可用
        try:
            rag = await registry.get(scope.workspace)
            # 两段式第一段：只检索不生成 → citations 事件 + 预置关键词的 param
            citations, param = await query_service.retrieve_citations(
                registry, rag, scope.workspace, body.query, ctx.history, opts
            )
            if citations:
                yield _sse("citations", citations)
            async for token in query_service.stream_answer(
                registry, rag, scope.workspace, body.query, param
            ):
                answer_parts.append(token)
                yield _sse("token", {"content": token})
            # chunks 数是普通路径是否真流式的直接证据：=1 即整块到达
            logger.info(
                "查询流完成",
                extra={
                    "session_id": ctx.session_id,
                    "chunks": len(answer_parts),
                    "chars": len("".join(answer_parts)),
                },
            )
            await query_service.save_message(
                get_pool(), conversation_id=ctx.session_id, role="assistant",
                content="".join(answer_parts), citations=citations,
            )
            yield _sse("done", {"session_id": ctx.session_id})
        except (asyncio.CancelledError, GeneratorExit):
            # 客户端断开（页面关闭/取消请求）：这两类是 BaseException，
            # except Exception 接不住。落库已产出部分保证下一轮历史连贯；
            # GeneratorExit 后禁止再 yield，保存完必须原样上抛。
            if answer_parts:
                await query_service.save_message(
                    get_pool(), conversation_id=ctx.session_id, role="assistant",
                    content="".join(answer_parts),
                    citations=citations,
                )
                logger.info(
                    "客户端断开，已保存部分回复",
                    extra={"session_id": ctx.session_id, "chars": len("".join(answer_parts))},
                )
            raise
        except Exception:
            logger.exception("查询流式处理异常", extra={"workspace": scope.workspace})
            if answer_parts:
                # 已产出部分也算回复历史，多轮连贯性优先
                await query_service.save_message(
                    get_pool(), conversation_id=ctx.session_id, role="assistant",
                    content="".join(answer_parts),
                    citations=citations,
                )
            yield _sse("error", {"message": "查询处理失败，请稍后重试"})

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


@router.get("/{kb_id}/sessions", responses=err_responses(401, 403))
async def list_sessions(
    scope: TenantScope = Depends(tenant_workspace),
) -> list[dict]:
    """本人的会话列表（最近活跃在前；标题/自定义标记来自会话表）。"""
    rows = await conversation_repo.list_sessions(
        get_pool(),
        tenant_id=scope.user.tenant_id,
        user_id=scope.user.id,
        kb_id=scope.kb_id,
    )
    return [
        {
            "session_id": r["session_id"],
            "title": r["title"],
            "custom_title": r["custom_title"],
            "msg_count": r["msg_count"],
            "last_active_at": r["last_active_at"],
        }
        for r in rows
    ]


@router.patch(
    "/{kb_id}/sessions/{session_id}",
    responses=err_responses(400, 401, 403, 404, 422),
)
async def rename_session(
    session_id: str,
    body: SessionRenameIn,
    scope: TenantScope = Depends(tenant_workspace),
    _w: CurrentUser = Depends(require_scope_write),
) -> dict:
    """会话改名（title_custom 置真，此后不被自动标题覆盖）。"""
    title = body.title.strip()
    if not title:
        raise BadRequestError("标题不能为空白")
    row = await conversation_repo.rename_session(
        get_pool(),
        tenant_id=scope.user.tenant_id,
        user_id=scope.user.id,
        kb_id=scope.kb_id,
        session_id=session_id,
        title=title,
    )
    if row is None:
        raise NotFoundError("会话不存在")
    return {
        "session_id": str(row["id"]),
        "title": row["title"],
        "custom_title": row["title_custom"],
    }


@router.delete(
    "/{kb_id}/sessions/{session_id}",
    status_code=204,
    responses=err_responses(401, 403, 404),
)
async def delete_session(
    session_id: str,
    scope: TenantScope = Depends(tenant_workspace),
    _w: CurrentUser = Depends(require_scope_write),
) -> None:
    """删除会话（消息外键级联清除）。摘录不受影响（D5）。"""
    deleted = await conversation_repo.delete_session(
        get_pool(),
        tenant_id=scope.user.tenant_id,
        user_id=scope.user.id,
        kb_id=scope.kb_id,
        session_id=session_id,
    )
    if not deleted:
        raise NotFoundError("会话不存在")


@router.get(
    "/{kb_id}/sessions/{session_id}/messages",
    responses=err_responses(400, 401, 403, 404, 422),
)
async def get_session_messages(
    kb_id: str,
    session_id: str,
    scope: TenantScope = Depends(tenant_workspace),
) -> list[dict]:
    """恢复历史会话用的全量消息（时间正序）。会话归属本人才可见。"""
    if len(session_id) > 64:
        raise BadRequestError("会话标识不合法")
    # 归属校验：非本人/不存在的会话一律 404（不暴露存在性）
    conv_id = await conversation_repo.ensure_session(
        get_pool(),
        tenant_id=scope.user.tenant_id,
        user_id=scope.user.id,
        kb_id=scope.kb_id,
        session_id=session_id,
    )
    if conv_id is None:
        raise NotFoundError("会话不存在")
    rows = await conversation_repo.list_messages(get_pool(), conversation_id=conv_id)
    out: list[dict] = []
    for r in rows:
        cits = r["citations"]
        if isinstance(cits, str):  # asyncpg 读 JSONB 得到 str（踩坑位）
            try:
                cits = json.loads(cits)
            except (ValueError, TypeError):
                cits = None
        out.append(
            {
                "role": r["role"],
                "content": r["content"],
                "created_at": r["created_at"],
                "citations": cits,
            }
        )
    return out
