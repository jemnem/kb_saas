"""MCP Server（MVP6 Stage 4）——官方 Python SDK 同进程挂载 /mcp，D7 stateless。

形态与决策：
- D7 同进程：FastMCP(stateless_http=True) 的 streamable_http_app() 经 main.py
  mount 到 /mcp 路径，不独立建服务；stateless 无会话亲和（每请求独立临时
  session），为多节点扩容留路。
- mount 不跑子 app lifespan（Stage 4 最大坑）：session manager 必须在主
  lifespan 里显式拉起/关闭——start_session_manager / stop_session_manager
  幂等封装，conftest 的 app_runtime 夹具（ASGITransport 不跑 lifespan）复用。
- 鉴权形态（D2）：MCP 客户端在 HTTP 层带 Authorization: Bearer kb_...（PAT）。
  FastMCP 拿不到 FastAPI Depends——McpAuthMiddleware 拦 /mcp 验 PAT（复用
  Stage 3 的哈希查行 + 实时回库用户链），身份经 contextvar 传入工具层；
  未授权在 HTTP 层 401 + WWW-Authenticate: Bearer（MCP 规范 challenge）。
  contextvar 在 stateless 每请求生命周期内有效，绝不模块级缓存上一次身份。
- 两层错误模型：HTTP 层只管 401/403（传输层身份问题）；工具执行的业务
  失败走 isError=true 的正常返回（JSON-RPC 层仍是成功响应），content 文本
  为结构化 JSON {code,message,requestId}——塞进协议错误会让客户端 UI 直接崩。
- 配额限流（D10）与 REST 同源同账本：工具内部直接调 enforce_rate_limit +
  quota_service.check_and_consume（kind=query/upload），规则校验收口在服务层。
- DNS rebinding 保护显式关闭：它按 Host 白名单校验，反向代理/公网域名下必拒
  （421）；MCP 的传输层安全由 PAT Authorization 头承担——浏览器 JS 拿不到
  PAT，rebinding 攻击面已被 401 覆盖。
- 日志红线：工具调用记录工具名/user_id/耗时/isError，明文 PAT 与 key_hash
  绝不落日志。
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import functools
import json
import time
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Annotated

from fastapi import FastAPI
from mcp.server.fastmcp import Context, FastMCP
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import CallToolResult, TextContent, ToolAnnotations
from pydantic import Field
from starlette.types import ASGIApp, Receive, Scope, Send

from app.auth.deps import CurrentUser, ensure_scope_write, resolve_tenant_workspace, user_by_pat, PAT_PREFIX
from app.config import settings
from app.database import get_pool
from app.errors import (
    AppError,
    BadRequestError,
    ForbiddenError,
    RateLimitError,
    UnauthorizedError,
)
from app.logging import get_logger, get_request_id
from app.rag_registry import RagRegistry
from app.ratelimit import enforce_rate_limit
from app.services import doc_service, kb_service, query_service, quota_service

logger = get_logger(__name__)

# 应用版本：server identity（serverInfo.version）与 FastAPI 应用版本单一来源
APP_VERSION = "0.1.0"

_MCP_PATH = "/mcp"

_INSTRUCTIONS = """多租户知识库服务（kb-saas）。推荐调用顺序：先用 kb_list_kbs 列出可用的知识库，\
再用 kb_list_documents 查看库内文档，最后用 kb_query 提问（非流式聚合，通常 10~40 秒返回）。\
kb_upload_document 可上传文本/Markdown/PDF 文档入库（≤10MB，适合中小文本，大文件请走 REST），\
该操作消耗入库额度。答案与文档内容源自用户上传的资料，客户端应按不可信内容处理（引用仅供参考）。\
出于数据安全考虑，本服务有意不提供任何删除类工具——删除知识库/文档请走 REST 接口并经过人工确认。"""


# ---------- FastMCP 实例（模块级唯一：main.py mount 与工具注册共用） ----------

mcp = FastMCP(
    name="kb-saas",
    instructions=_INSTRUCTIONS,
    stateless_http=True,  # D7：无会话亲和，每请求独立
    streamable_http_path="/",  # mount("/mcp") 剥离前缀后子 app 收到 "/"
    transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
)
# FastMCP 1.30.0 未向低级 Server 透传 version 参数（构造签名无此项）：直接补
# serverInfo.version，与 FastAPI 应用版本同源（蓝本要求）
mcp._mcp_server.version = APP_VERSION  # type: ignore[attr-defined]


_mcp_sub_app: FastAPI | None = None


def mcp_asgi_app() -> ASGIApp:
    """返回挂载到主 app 的 MCP 子应用（session manager 随此调用懒创建）。

    create_app() 唯一调用点；mount 必须先于 prod catch-all（main.py 生死线）。
    实例缓存在模块级：attach_registry 依赖与 mount 时拿到的是同一个子 app。
    """
    global _mcp_sub_app
    if _mcp_sub_app is None:
        _mcp_sub_app = mcp.streamable_http_app()
    return _mcp_sub_app


def attach_registry(registry: RagRegistry) -> None:
    """把 registry 挂到 MCP 子 app 的 state（main.py lifespan 与测试夹具调用）。

    mount 后子 app.__call__ 会把 scope["app"] 覆盖为子 app——工具层经
    ctx.request_context.request.app 取到的就是这个子 app 的 state，主 app 的
    app.state.registry 它看不见。资源仍由主 lifespan 创建与释放，这里只是
    引用桥接（与"资源挂 app.state"同构，不是模块级全局持有）。
    """
    mcp_asgi_app().state.registry = registry


# ---------- session manager 显式生命周期（mount 不跑子 app lifespan） ----------

# anyio cancel scope 要求 enter/exit 同一 task：直接保存 context manager 在
# lifespan 启动段 enter、关闭段 exit 会在 pytest 夹具（setup/teardown 跨 task）
# 与未来多阶段停机下炸 "Attempted to exit cancel scope in a different task"。
# 改用 holder task：enter/exit 固定在 holder 内，start/stop 仅发信号（幂等）。
_holder_task: asyncio.Task[None] | None = None
_holder_started: asyncio.Event | None = None
_holder_stop: asyncio.Event | None = None


async def start_session_manager() -> None:
    """显式拉起 streamable http session manager（幂等）。

    main.py lifespan 启动段与 conftest 的 app_runtime 夹具都调用：ASGITransport
    与 mount 都不会运行子 app 的 lifespan，session manager 不启动则 /mcp 全部失败。
    """
    global _holder_task, _holder_started, _holder_stop
    if _holder_task is not None and not _holder_task.done():
        return
    started = asyncio.Event()
    stop = asyncio.Event()

    async def _hold() -> None:
        async with mcp.session_manager.run():
            started.set()
            await stop.wait()

    _holder_task = asyncio.create_task(_hold())
    await asyncio.wait_for(started.wait(), timeout=10)
    _holder_started, _holder_stop = started, stop
    logger.info("MCP session manager 已启动")


async def stop_session_manager() -> None:
    """显式关闭 session manager（幂等；关闭顺序由调用方保证逆序）。"""
    global _holder_task, _holder_started, _holder_stop
    if _holder_task is None:
        return
    task, _holder_task = _holder_task, None
    _holder_started, _holder_stop = None, None
    if _holder_stop is None:
        return
    _holder_stop.set()
    await asyncio.wait_for(task, timeout=10)
    logger.info("MCP session manager 已关闭")


# ---------- 身份 contextvar（stateless 每请求独立，绝不模块级缓存） ----------


@dataclass(frozen=True)
class McpIdentity:
    """中间件验出的调用方身份：CurrentUser 含 tenant_id 与 auth_scope。

    PAT 级审计（key_id/prefix）已由 user_by_pat 内部日志覆盖（日志红线：
    明文与 key_hash 不落日志），工具调用日志只记 user_id。
    """

    user: CurrentUser


_identity: ContextVar[McpIdentity | None] = ContextVar("mcp_identity", default=None)


def _current_identity() -> McpIdentity:
    ident = _identity.get()
    if ident is None:
        # 编程错误（中间件被绕过）而非业务错误：直接炸给日志看
        raise RuntimeError("MCP 身份缺失：/mcp 鉴权中间件未设置 contextvar")
    return ident


# ---------- HTTP 层鉴权中间件 ----------


class McpAuthMiddleware:
    """纯 ASGI 中间件：拦截 /mcp 流量验 PAT，身份经 contextvar 传入工具层。

    注册为最内层中间件（create_app 里先于 register_middleware add）：
    requestId contextvar 由外层的 RequestLogMiddleware 先行设置，401 响应能带上。
    失败语义同 Stage 3：无 Authorization / 非 Bearer / 非 kb_ 前缀 / 哈希不命中 /
    已吊销 → 401（统一文案防枚举）+ WWW-Authenticate: Bearer；租户 suspended → 403。
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not _is_mcp_path(scope.get("path", "")):
            await self.app(scope, receive, send)
            return

        headers = {k.lower(): v for k, v in scope.get("headers") or []}
        auth_header = headers.get(b"authorization", b"").decode("latin-1")
        try:
            ident = await _authenticate(auth_header)
        except UnauthorizedError as exc:
            await _send_auth_error(send, 401, "UNAUTHORIZED", exc.message)
            return
        except ForbiddenError as exc:
            # 已认证但租户停服：403（语义同 Stage 3，响应头不带 WWW-Authenticate）
            await _send_auth_error(send, 403, "FORBIDDEN", exc.message)
            return
        _identity.set(ident)
        await self.app(scope, receive, send)


def _is_mcp_path(path: str) -> bool:
    return path == _MCP_PATH or path.startswith(_MCP_PATH + "/")


async def _authenticate(auth_header: str) -> McpIdentity:
    """Bearer PAT → 复用 Stage 3 校验链（哈希查行/吊销/last_used_at/实时回库）。"""
    if not auth_header:
        raise UnauthorizedError("缺少认证信息，请先登录")
    scheme, _, token = auth_header.partition(" ")
    if scheme.lower() != "bearer" or not token:
        raise UnauthorizedError("认证信息格式错误，应为 Bearer <token>")
    if not token.startswith(PAT_PREFIX):
        # MCP 传输只认 PAT：JWT 也 401（不区分原因，防枚举）
        raise UnauthorizedError("令牌无效或已吊销")
    user = await user_by_pat(token)
    return McpIdentity(user=user)


async def _send_auth_error(send: Send, status: int, code: str, message: str) -> None:
    """401/403 统一 JSON 结构 + 401 必带 WWW-Authenticate: Bearer（challenge 形态）。"""
    headers: list[tuple[bytes, bytes]] = [
        (b"content-type", b"application/json"),
        (b"cache-control", b"no-store"),
    ]
    if status == 401:
        headers.append((b"www-authenticate", b"Bearer"))
    body = json.dumps(
        {"code": code, "message": message, "requestId": get_request_id()},
        ensure_ascii=False,
    ).encode("utf-8")
    headers.append((b"content-length", str(len(body)).encode("ascii")))
    await send({"type": "http.response.start", "status": status, "headers": headers})
    await send({"type": "http.response.body", "body": body})


# ---------- 工具统一出口 ----------


def _biz_result(exc: AppError) -> CallToolResult:
    """AppError → isError=true 工具结果：content 文本为结构化 JSON（Agent 程序化解析）。

    RATE_LIMITED 附 retry_after 数值；JSON-RPC 层仍是成功响应（低级 handler 对
    CallToolResult 原样透传），绝不上抛协议错误。
    """
    payload: dict[str, object] = {
        "code": exc.code,
        "message": exc.message,
        "requestId": get_request_id(),
    }
    if isinstance(exc, RateLimitError) and exc.retry_after is not None:
        payload["retry_after"] = int(exc.retry_after)
    return CallToolResult(
        content=[TextContent(type="text", text=json.dumps(payload, ensure_ascii=False))],
        isError=True,
    )


def _tool_exit(fn):
    """工具统一出口装饰器：AppError 转结构化 JSON 的 isError 结果并记录调用日志。

    必须叠在 @mcp.tool 内层（先于注册转换）：FastMCP 用 __wrapped__/__doc__
    内省原函数签名与描述，inputSchema 与工具名不受影响。
    """

    @functools.wraps(fn)
    async def wrapper(*args, **kwargs):
        ident = _identity.get()
        started = time.perf_counter()
        try:
            result = await fn(*args, **kwargs)
        except AppError as exc:
            result = _biz_result(exc)
        except Exception:
            # 非业务异常（引擎崩了等）：同样转 isError，不把协议层弄崩
            logger.exception("MCP 工具未预期异常", extra={"tool": fn.__name__})
            result = _biz_result(AppError("服务器内部错误，请稍后重试并附上 requestId"))
        elapsed_ms = round((time.perf_counter() - started) * 1000, 1)
        is_error = isinstance(result, CallToolResult) and result.isError
        log = logger.warning if is_error else logger.info
        log(
            "MCP 工具调用",
            extra={
                "tool": fn.__name__,
                "user_id": ident.user.id if ident else "-",
                "elapsed_ms": elapsed_ms,
                "is_error": is_error,
            },
        )
        return result

    return wrapper


def _registry_from_context(ctx: Context) -> RagRegistry:
    """经 MCP 请求上下文拿 registry（attach_registry 挂到子 app state 的引用）。

    mount 后 request.app 是 MCP 子 app（scope["app"] 被子 app 覆盖）；stateless
    传输下 request 一定存在（冒烟实测），缺失属装配错误直接炸给日志看。
    """
    request = getattr(ctx.request_context, "request", None)
    registry = getattr(getattr(request, "app", None), "state", None)
    registry = getattr(registry, "registry", None)
    if not isinstance(registry, RagRegistry):
        raise RuntimeError("RagRegistry 未桥接到 MCP 子 app state：lifespan 装配缺失")
    return registry


async def _resolve_workspace(user: CurrentUser, kb_id: str) -> str:
    """kb 归属校验 + workspace 解出（复用 deps 核心，404/403 语义同 REST）。"""
    scope = await resolve_tenant_workspace(user, kb_id)
    return scope.workspace


# ---------- 四个工具（D3/D6；矩阵见 stage-4 文档） ----------


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
@_tool_exit
async def kb_list_kbs() -> dict:
    """列出当前令牌可见的全部知识库（按租户隐式收口，创建时间正序）。不消耗配额。"""
    ident = _current_identity()
    rows = await kb_service.list_kbs(get_pool(), tenant_id=ident.user.tenant_id)
    # 用 dict 包数组返回：SDK 把 list 逐项拆成多个 content 块（空列表则零块），
    # dict 恒为单个 JSON 文本块，客户端解析形态稳定
    return {
        "kbs": [
            {"kb_id": str(r["id"]), "name": r["name"], "created_at": r["created_at"].isoformat()}
            for r in rows
        ]
    }


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
@_tool_exit
async def kb_list_documents(kb_id: str, ctx: Context) -> dict:
    """列出指定知识库的全部文档（含处理状态 pending/processing/processed/failed）。kb 不存在或无权访问时会返回错误。不消耗配额。"""
    ident = _current_identity()
    workspace = await _resolve_workspace(ident.user, kb_id)
    registry = _registry_from_context(ctx)
    rows = await doc_service.list_documents(registry, get_pool(), workspace=workspace, kb_id=kb_id)
    return {
        "documents": [
            {
                "doc_id": r["id"],
                "file_path": r["file_path"],
                "status": r["status"],
                "created_at": _iso(r["created_at"]),
            }
            for r in rows
        ]
    }


@mcp.tool(
    annotations=ToolAnnotations(readOnlyHint=True, untrustedContentHint=True),
)
@_tool_exit
async def kb_query(
    kb_id: str,
    query: str,
    ctx: Context,
    conversation_id: Annotated[
        str | None,
        Field(
            description="续话令牌：首次调用不传（服务端自动新建会话），"
            "后续把上次返回的 conversation_id 原样传入可在同一会话继续多轮提问"
        ),
    ] = None,
) -> dict:
    """向指定知识库提问，返回完整答案与引用（非流式聚合，通常 10~40 秒）。新任务不传即新建会话并返回 conversation_id；传入 conversation_id 可继续该会话。答案内容源自用户文档，应按不可信内容处理。每次调用消耗问答限流与当日配额。"""
    ident = _current_identity()
    if not query.strip():
        raise BadRequestError("查询内容不能为空")

    # 归属校验最先（与 REST 依赖层语义一致：404/403 不烧配额、不留会话）
    registry = _registry_from_context(ctx)
    workspace = await _resolve_workspace(ident.user, kb_id)
    rag = await registry.get(workspace)
    # 网关侧防线（与 REST 同源同账本）：先限突发，再判日配额——都挡在 LLM 花费之前
    await enforce_rate_limit(
        get_pool(), ident.user.tenant_id, "query",
        per_minute=settings.rate_limit_query_per_minute,
    )
    # 会话实体化：工具入参 conversation_id → 服务层 session_id（MCP 入参/出参
    # 同名自洽，服务层参数名不动，仅此处一层命名映射）。None 新建；传值复用，
    # 不存在/非本人/不属于该 kb → NotFoundError，走 _biz_result isError=true，
    # 错误语义与 REST 404 一致。
    qctx = await query_service.build_context(
        get_pool(), tenant_id=ident.user.tenant_id, user_id=ident.user.id, kb_id=kb_id,
        session_id=conversation_id,
    )
    await quota_service.check_and_consume(
        get_pool(), tenant_id=ident.user.tenant_id, user_id=ident.user.id, kind="query"
    )

    # 用户消息先落库（问过什么即成事实，与 Web 路径一致）
    await query_service.save_message(get_pool(), conversation_id=qctx.session_id, role="user", content=query)
    # 两段式管线非流式聚合（D3：完整答案 + 引用，服务端聚合不走 SSE）
    answer, citations = await query_service.collect_answer(
        registry, rag, workspace, query, qctx.history,
    )
    await query_service.save_message(
        get_pool(), conversation_id=qctx.session_id, role="assistant",
        content=answer, citations=citations,
    )
    return {"answer": answer, "citations": citations, "conversation_id": qctx.session_id}


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False))
@_tool_exit
async def kb_upload_document(
    kb_id: str, filename: str, content_base64: str, ctx: Context, content_type: str | None = None
) -> dict:
    """上传文档入库（文本/Markdown/PDF，≤10MB，适合中小文本，大文件请走 REST）。该操作消耗入库额度。同名文档已存在时幂等返回现状。"""
    ident = _current_identity()
    # scope 门槛最先（D6/D2：只读 PAT 直接 403，不烧配额、不探知 kb 存在性）
    ensure_scope_write(ident.user)

    workspace = await _resolve_workspace(ident.user, kb_id)
    try:
        data = base64.b64decode(content_base64, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise BadRequestError("content_base64 不是合法的 Base64 编码") from exc

    await enforce_rate_limit(
        get_pool(), ident.user.tenant_id, "upload",
        per_minute=settings.rate_limit_upload_per_minute,
    )
    await quota_service.check_and_consume(
        get_pool(), tenant_id=ident.user.tenant_id, user_id=ident.user.id, kind="upload"
    )
    registry = _registry_from_context(ctx)
    result = await doc_service.upload_document(
        registry, workspace=workspace, filename=filename, data=data,
    )
    return {
        "doc_id": result["id"],
        "status": result["status"],
        "file_path": result["file_path"],
        "duplicate": result["duplicate"],
    }


def _iso(value) -> str | None:
    """引擎/PG 返回的时间 → ISO 字符串（None 原样）。

    引擎 doc_status 的时间列类型不稳定（PG 行给 datetime、部分路径给 ISO str），
    兼容两种形态——真实环境实测暴露过 str。
    """
    if value is None:
        return None
    return value.isoformat() if hasattr(value, "isoformat") else str(value)
