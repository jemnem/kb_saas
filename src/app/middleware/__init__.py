"""中间件装配（Stage 3）：requestId → 访问日志 → CORS，顺序在此一处定死。

规则：
- 运行顺序 = CORS（最外）→ requestId → 访问日志 → 路由。
  Starlette 是"后添加的在最外层"，所以 add_middleware 的书写顺序与运行顺序相反。
- requestId 尊重网关透传的 x-request-id（分布式链路要串起来），没有则生成；
  回写响应头让客户端也能拿它报障。
- 访问日志只记 method/path/status/耗时——请求体属于用户数据，禁止整段落盘。
- 纯 ASGI 写法而非 BaseHTTPMiddleware：contextvar 不跨任务，行为可预期。
"""

from __future__ import annotations

import time
from typing import Any, Awaitable, Callable

from fastapi import FastAPI
from starlette.middleware.cors import CORSMiddleware
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.config import settings
from app.logging import get_logger, get_request_id, set_request_id

logger = get_logger("app.access")

# 非 2xx/3xx 才打 warning，方便日志里直接 grep
_LEVEL_BY_STATUS = lambda status: (
    "info" if status < 400 else "warning" if status < 500 else "error"
)


class RequestLogMiddleware:
    """纯 ASGI 中间件：一个请求 = 一个 requestId + 一条访问日志。"""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":  # websocket/lifespan 原样放行
            await self.app(scope, receive, send)
            return

        headers = dict(scope.get("headers") or [])
        inbound = headers.get(b"x-request-id")
        set_request_id(
            inbound.decode("ascii", "ignore") if inbound else None
        )

        start = time.perf_counter()
        status_holder: list[int] = []

        async def send_wrapper(message: Message) -> None:
            if message["type"] == "http.response.start":
                status_holder.append(message["status"])
                headers = message.setdefault("headers", [])
                headers.append((b"x-request-id", get_request_id().encode()))
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        finally:
            status = status_holder[0] if status_holder else 500
            elapsed_ms = round((time.perf_counter() - start) * 1000, 1)
            log = getattr(logger, _LEVEL_BY_STATUS(status))
            log(
                "访问",
                extra={
                    "method": scope.get("method"),
                    "path": scope.get("path"),
                    "status": status,
                    "elapsed_ms": elapsed_ms,
                },
            )


def register_middleware(application: FastAPI) -> None:
    """create_app() 唯一调用点。书写顺序：最内层的先写。"""
    application.add_middleware(RequestLogMiddleware)
    application.add_middleware(
        CORSMiddleware,
        allow_origins=list(settings.cors_origins),  # 显式来源，禁止 *
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "DELETE", "PATCH"],
        allow_headers=["*"],
        expose_headers=["x-request-id"],  # 前端要读到 requestId 才能报障
    )
