"""查询路由：SSE 流式问答。

SSE 事件约定（data 均为单行 JSON）：
  meta  → {"session_id": "..."}          流的第一条事件，客户端凭它续会话
  token → {"content": "..."}             增量文本
  done  → {"session_id": "..."}          正常结束
  error → {"message": "..."}             流中失败（HTTP 头已发出，只能用事件告知）

时序与落库：开流先发 meta，然后存用户消息 → 流式转发 → finally 存 assistant
（客户端断开也存已产出部分，保证下一轮历史连贯）。错误路径发 error 事件。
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
        try:
            rag = await registry.get(scope.workspace)
            async for token in query_service.stream_answer(
                registry, rag, scope.workspace, body.query, ctx.history
            ):
                answer_parts.append(token)
                yield _sse("token", {"content": token})
            await query_service.save_message(
                get_pool(), tenant_id=scope.user.tenant_id, kb_id=scope.kb_id,
                session_id=ctx.session_id, role="assistant",
                content="".join(answer_parts),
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
                    content="".join(answer_parts),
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
                    content="".join(answer_parts),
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
