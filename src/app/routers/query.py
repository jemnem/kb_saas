"""查询路由：SSE 订阅转发 + 查询异步 job（202 + 轮询）+ 会话管理（MVP3 功能一）。

SSE 事件约定（data 均为单行 JSON，契约与重构前一字不改，前端零改动）：
  meta      → {"session_id": "..."}          流的第一条事件，客户端凭它续会话
  citations → {chunks/entities/relationships} 检索到的溯源材料（MVP3 功能三；
               meta 之后、首个 token 之前；bypass/无材料时不发）
  token     → {"content": "..."}             增量文本
  done      → {"session_id": "..."}          正常结束
  error     → {"message": "..."}             流中失败（HTTP 头已发出，只能用事件告知）

生成与推送解耦（MVP6 Stage 6，待解决问题 §2.1）：SSE handler 只做"订阅转发"
——提交逻辑与异步 job 出口共用（query_service.submit_query_job），事件经进程内
asyncio.Queue 从后台生成任务转发给客户端。断开语义反转：客户端断开只取消转发
循环（CancelledError/GeneratorExit 只属于转发层），后台任务继续生成并完整落库
——下次访问该会话自动带上完整历史；绝不再有"断开保存截断回复"分支。

异步 job 出口（Agent 友好，无需消费 SSE）：
  POST /kb/{kb_id}/query/job → 202 {job_id, status:"pending", conversation_id}
  （限流/配额"提交即计"，429 带头族；kb 越权 403；session 404）
  GET  /queries/{job_id}     → 200 {job_id, status, conversation_id} + completed:
  answer/citations；failed: error。非本人/不存在 → 404。轮询限流 poll
  （Stage 7 决策 30/min）：归属校验先于限流，参数级 404 不烧窗口。

会话（MVP3）：session_id 即 conversation_session.id，归属创建它的用户；
提问带不存在/非本人的 session_id → 404；改名/删除接口按用户隔离。

PAT scope 贯通（MVP6 Stage 3）：写端点统一挂 require_scope_write，只读 PAT
403 INSUFFICIENT_SCOPE。本模块写端点清单（Stage 4 MCP 层复用同一判断）：
PATCH /kb/{kb_id}/sessions/{session_id}（改名）、DELETE /kb/{kb_id}/sessions/{session_id}
（删会话）。POST /kb/{kb_id}/query 与 /query/job 属查询类（问答）不挂——只读
PAT 可提问；GET /queries/{job_id} 同为只读。
"""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator
from typing import Literal

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.auth.deps import CurrentUser, TenantScope, current_user, require_scope_write, tenant_workspace
from app.database import get_pool
from app.deps import get_registry
from app.config import settings
from app.errors import BadRequestError, NotFoundError, err_responses
from app.logging import get_logger
from app.rag_registry import RagRegistry
from app.ratelimit import enforce_rate_limit
from app.repos import conversation_repo, query_job_repo
from app.services import query_service

logger = get_logger(__name__)

router = APIRouter(prefix="/kb", tags=["query"])
# job 轮询端点在顶层命名空间（/queries/{job_id}），不入 /kb 前缀：
# Agent 凭 job_id 取结果，无需先知道 kb_id
job_router = APIRouter(tags=["query"])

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


def _build_opts(body: QueryIn) -> query_service.QueryOptions:
    """请求体 → 单次问答配置（SSE 与 job 两条出口共用）。"""
    return query_service.QueryOptions(
        mode=body.mode,
        response_type=body.response_type,
        user_prompt=body.user_prompt,
        top_k=body.top_k,
        chunk_top_k=body.chunk_top_k,
        max_total_tokens=body.max_total_tokens,
    )


def _history_turns(body: QueryIn) -> int:
    return body.history_turns if body.history_turns is not None else query_service.DEFAULT_HISTORY_TURNS


async def _gate_and_submit(
    body: QueryIn, scope: TenantScope, registry: RagRegistry
) -> query_service.JobSubmission:
    """两条查询出口共用的提交段：空查询校验 → 分钟限流（429 挡在一切花费
    之前）→ query_service.submit_query_job（会话实体化 → 配额提交即计 →
    user 消息落库 → job 行 → 后台生成任务）。"""
    if not body.query.strip():
        raise BadRequestError("查询内容不能为空")
    await enforce_rate_limit(
        get_pool(),
        scope.user.tenant_id,
        "query",
        per_minute=settings.rate_limit_query_per_minute,
    )
    return await query_service.submit_query_job(
        get_pool(),
        tenant_id=scope.user.tenant_id,
        user_id=scope.user.id,
        kb_id=scope.kb_id,
        registry=registry,
        workspace=scope.workspace,
        query=body.query,
        session_id=body.session_id,
        opts=_build_opts(body),
        history_turns=_history_turns(body),
    )


@router.post("/{kb_id}/query/job", status_code=202,
             responses=err_responses(400, 401, 403, 404, 422, 429))
async def create_query_job(
    body: QueryIn,
    scope: TenantScope = Depends(tenant_workspace),
    registry: RagRegistry = Depends(get_registry),
) -> JSONResponse:
    """提交查询异步 job：202 + job_id，后台生成完整回复落库，GET /queries/{job_id} 轮询。

    配额"提交即计"：限流与配额在响应前完成（失败不退，LLM 花费已发生的
    语义一致）；429 带 Retry-After/RateLimit 头族。
    """
    sub = await _gate_and_submit(body, scope, registry)
    return JSONResponse(
        status_code=202,
        content={
            "job_id": sub.job_id,
            "status": "pending",
            "conversation_id": sub.conversation_id,
        },
    )


@router.post("/{kb_id}/query", responses=err_responses(400, 401, 403, 404, 422, 429))
async def query_kb(
    body: QueryIn,
    scope: TenantScope = Depends(tenant_workspace),
    registry: RagRegistry = Depends(get_registry),
) -> StreamingResponse:
    """问答（SSE 订阅转发）。事件契约与重构前一字不改，Web 前端零改动。

    提交逻辑与异步 job 出口共用（建 job + 后台生成任务）；本 handler 只从
    进程内队列逐条转发事件。断开只断转发：取消发生在 await queue.get()，
    except 分支零落库——后台任务继续生成并完整落库（待解决问题 §2.1 期望）。

    这里刻意没有任何 try/except：转发层的取消（CancelledError/GeneratorExit）
    原样上抛即"仅退出转发循环"；生成层的异常边界在 query_service.run_job
    内部独立处理（两套 try/except 结构上分开，混写必然写错——踩坑预留）。
    """
    sub = await _gate_and_submit(body, scope, registry)

    async def event_stream() -> AsyncIterator[str]:
        yield _sse("meta", {"session_id": sub.conversation_id})
        while True:
            item = await sub.queue.get()  # 断开时在此被取消：只断转发
            if item is None:  # 任务收尾哨兵（done callback 兜底）
                return
            yield _sse(item["event"], item["data"])
            if item["event"] in ("done", "error"):
                return

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


@job_router.get("/queries/{job_id}", responses=err_responses(401, 404, 429))
async def get_query_job(
    job_id: str,
    user: CurrentUser = Depends(current_user),
) -> dict:
    """轮询查询 job：completed 才带 answer/citations；failed 带 error。

    结果正文从 conversation_message 读（单一事实来源，assistant 落库与
    mark_completed 同事务保证原子可见）；轮询已完成的 job 幂等返回。
    非本人/不存在/非法 UUID 一律 404（不暴露存在性）。限流 poll（30/min）
    挂在归属校验之后——先 404 后 429（"参数级 404 不烧窗口"同款原则）；
    429 走全局处理器带 Retry-After/RateLimit 头族，kind=poll 独立窗口，
    与提交限流同账本不同类。
    """
    try:
        uuid.UUID(job_id)  # 非法 UUID 按不存在处理，不让 asyncpg 报 500
    except ValueError as exc:
        raise NotFoundError("任务不存在") from exc
    row = await query_job_repo.get(
        get_pool(), tenant_id=user.tenant_id, user_id=user.id, job_id=job_id,
    )
    if row is None:
        raise NotFoundError("任务不存在")
    # 归属校验通过才计限流（rate_limit_window.kind 是自由 TEXT，poll 直接可用）
    await enforce_rate_limit(
        get_pool(),
        user.tenant_id,
        "poll",
        per_minute=settings.rate_limit_poll_per_minute,
    )
    out: dict = {
        "job_id": str(row["id"]),
        "status": row["status"],
        "conversation_id": str(row["conversation_id"]),
    }
    if row["status"] == "completed":
        cits = row["citations"]
        if isinstance(cits, str):  # asyncpg 读 JSONB 得到 str（踩坑位）
            try:
                cits = json.loads(cits)
            except (ValueError, TypeError):
                cits = None
        out["answer"] = row["answer"]
        out["citations"] = cits
    elif row["status"] == "failed":
        out["error"] = row["error"]
    return out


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
