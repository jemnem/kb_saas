"""查询路由：SSE 流式问答。

SSE 事件约定（data 均为单行 JSON）：
  meta      → {"session_id": "..."}          流的第一条事件，客户端凭它续会话
  citations → {"citations": {...} | null}    材料级溯源（chunks/实体/关系），
                                             null = 无检索数据（空库/缓存命中），前端隐藏来源面板
  token     → {"content": "..."}             增量文本
  done      → {"session_id": "..."}          正常结束
  error     → {"message": "..."}             流中失败（HTTP 头已发出，只能用事件告知）

时序与落库：开流先发 meta → 存用户消息 → citations（检索完成即发）→ 流式转发
→ finally 存 assistant（带 citations 快照；客户端断开也存已产出部分）。
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator

from fastapi import APIRouter, Depends
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from app.auth.deps import TenantScope, tenant_workspace
from app.database import get_pool
from app.deps import get_registry
from app.config import settings
from app.errors import BadRequestError
from app.logging import get_logger
from app.rag_registry import RagRegistry
from app.ratelimit import enforce_rate_limit
from app.repos import conversation_repo
from app.services import query_service, quota_service

logger = get_logger(__name__)

router = APIRouter(prefix="/kb", tags=["query"])

_MAX_QUERY_LEN = 2000


class QueryIn(BaseModel):
    query: str = Field(min_length=1, max_length=_MAX_QUERY_LEN)
    session_id: str | None = Field(default=None, max_length=64)


def _sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


@router.post("/{kb_id}/query")
async def query_kb(
    body: QueryIn,
    scope: TenantScope = Depends(tenant_workspace),
    registry: RagRegistry = Depends(get_registry),
) -> StreamingResponse:
    """问答（SSE 流）。带该会话最近 5 轮历史注入引擎。"""
    if not body.query.strip():
        raise BadRequestError("查询内容不能为空")

    # 网关侧防线：先限突发（429），再判日配额（429）——都挡在 LLM 花费之前
    await enforce_rate_limit(
        get_pool(),
        scope.user.tenant_id,
        "query",
        per_minute=settings.rate_limit_query_per_minute,
    )
    await quota_service.check_and_consume(
        get_pool(), tenant_id=scope.user.tenant_id, user_id=scope.user.id, kind="query"
    )

    ctx = await query_service.build_context(
        get_pool(),
        tenant_id=scope.user.tenant_id,
        kb_id=scope.kb_id,
        session_id=body.session_id,
    )

    async def event_stream() -> AsyncIterator[str]:
        yield _sse("meta", {"session_id": ctx.session_id})
        await query_service.save_message(
            get_pool(), tenant_id=scope.user.tenant_id, kb_id=scope.kb_id,
            session_id=ctx.session_id, role="user", content=body.query,
        )
        answer_parts: list[str] = []
        citations: dict | None = None
        try:
            rag = await registry.get(scope.workspace)
            # 两段式第一段：检索（引用展示块 = 答案依据块，同一份检索喂给生成）
            citations, hl, ll = await query_service.retrieve_citations(
                rag, registry, scope.workspace, body.query
            )
            yield _sse("citations", {"citations": citations})
            async for token in query_service.stream_answer(
                registry, rag, scope.workspace, body.query, ctx.history,
                hl_keywords=hl, ll_keywords=ll,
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
                get_pool(), tenant_id=scope.user.tenant_id, kb_id=scope.kb_id,
                session_id=ctx.session_id, role="assistant",
                content="".join(answer_parts), citations=citations,
            )
            yield _sse("done", {"session_id": ctx.session_id})
        except (asyncio.CancelledError, GeneratorExit):
            # 客户端断开（页面关闭/取消请求）：这两类是 BaseException，
            # except Exception 接不住。落库已产出部分保证下一轮历史连贯；
            # GeneratorExit 后禁止再 yield，保存完必须原样上抛。
            if answer_parts:
                await query_service.save_message(
                    get_pool(), tenant_id=scope.user.tenant_id, kb_id=scope.kb_id,
                    session_id=ctx.session_id, role="assistant",
                    content="".join(answer_parts), citations=citations,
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
                    get_pool(), tenant_id=scope.user.tenant_id, kb_id=scope.kb_id,
                    session_id=ctx.session_id, role="assistant",
                    content="".join(answer_parts), citations=citations,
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


@router.get("/{kb_id}/sessions")
async def list_sessions(
    scope: TenantScope = Depends(tenant_workspace),
) -> list[dict]:
    """该知识库的会话列表（最近活跃在前，首条用户消息作标题）。"""
    rows = await conversation_repo.list_sessions(
        get_pool(), tenant_id=scope.user.tenant_id, kb_id=scope.kb_id
    )
    return [
        {
            "session_id": r["session_id"],
            "title": r["title"],
            "msg_count": r["msg_count"],
            "last_active_at": r["last_active_at"],
        }
        for r in rows
    ]


@router.get("/{kb_id}/sessions/{session_id}/messages")
async def get_session_messages(
    kb_id: str,
    session_id: str,
    scope: TenantScope = Depends(tenant_workspace),
) -> list[dict]:
    """恢复历史会话用的全量消息（时间正序）。"""
    if len(session_id) > 64:
        raise BadRequestError("会话标识不合法")
    rows = await conversation_repo.list_messages(
        get_pool(), tenant_id=scope.user.tenant_id, kb_id=scope.kb_id, session_id=session_id
    )
    return [
        {
            "role": r["role"],
            "content": r["content"],
            "citations": (
                json.loads(r["citations"])
                if isinstance(r["citations"], str) else r["citations"]
            ),
            "created_at": r["created_at"],
        }
        for r in rows
    ]
