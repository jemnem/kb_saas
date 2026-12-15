"""类型化错误体系——业务层抛"是什么错"，HTTP 层决定"怎么回"。

规则：
- 服务层/仓储层只抛 AppError 子类，绝不自己拼 HTTP 响应（三层架构的职责边界）。
- 错误码（code）是 API 契约：一经对外发布不再改名，客户端靠它做程序化判断。
- message 面向客户端，安全可回显；堆栈和内部细节只进日志（Stage 3 处理）。
- 状态映射集中在本文件一处，Stage 3 的全局异常处理器只认识 AppError 基类。

用法：
    raise NotFoundError("kb 不存在", details={"kb_id": kb_id})
"""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.logging import get_logger, get_request_id, redact

logger = get_logger(__name__)


class AppError(Exception):
    """所有业务异常的基类。

    code/status 定义在类属性上：子类只声明"默认是什么错"，
    实例化时无需重复传——调用点保持一行，异常类型即语义。
    """

    code: str = "INTERNAL_ERROR"
    status: int = 500

    def __init__(self, message: str, *, details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.message = message
        # details 只放非敏感上下文（资源 id、冲突字段名），会进日志与响应
        self.details: dict[str, Any] = details or {}

    def to_dict(self) -> dict[str, Any]:
        """Stage 3 全局异常处理器的统一响应结构：{"code", "message", "requestId"}。"""
        return {"code": self.code, "message": self.message, "details": self.details}


class BadRequestError(AppError):
    """参数语义非法（422 之外的业务性拒绝）。"""

    code = "BAD_REQUEST"
    status = 400


class UnauthorizedError(AppError):
    """未登录 / 令牌无效。"""

    code = "UNAUTHORIZED"
    status = 401


class ForbiddenError(AppError):
    """已登录但越权——不透露资源是否存在。"""

    code = "FORBIDDEN"
    status = 403


class NotFoundError(AppError):
    """资源不存在。"""

    code = "NOT_FOUND"
    status = 404


class InsufficientScopeError(ForbiddenError):
    """已认证但令牌作用域不足（MVP6 Stage 3：只读 PAT 调写端点）。

    继承 ForbiddenError（同为"已登录但越权"语义），code 独立成契约：
    客户端凭 INSUFFICIENT_SCOPE 区分"资源级越权"与"scope 级越权"。
    """

    code = "INSUFFICIENT_SCOPE"


class ConflictError(AppError):
    """状态冲突：重名、重复创建、非法状态迁移。"""

    code = "CONFLICT"
    status = 409


class RateLimitError(AppError):
    """配额或并发超限，客户端应退避重试。

    窗口信息（retry_after/limit/remaining）只走响应头（rate_limit_headers），
    不进 body——body 结构是冻结契约，details 继续留给非敏感上下文。
    缺窗口信息的限流抛点（如邮件频控）可以不传，对应头自动省略。
    """

    code = "RATE_LIMITED"
    status = 429

    def __init__(
        self,
        message: str,
        *,
        details: dict[str, Any] | None = None,
        retry_after: int | None = None,
        limit: int | None = None,
        remaining: int = 0,
    ) -> None:
        super().__init__(message, details=details)
        # retry_after：距可重试的秒数（窗口剩余/距次日 0 点）；None = 不可估
        self.retry_after = retry_after
        # limit：命中的上限（per_minute / 当日配额）；None = 抛点没带窗口信息
        self.limit = limit
        self.remaining = remaining


def rate_limit_headers(exc: RateLimitError) -> dict[str, str]:
    """RFC RateLimit 头族 + 标准 Retry-After（delta-seconds 整数，不用 HTTP-date）。

    429 随事务回滚抛出，窗口信息必须在 raise 前算好挂在异常上；缺窗口信息的
    限流只给有值的头，绝不给占位假值。仅限 RateLimitError 分支使用——其他
    错误挂限流头属于语义污染。
    """
    headers: dict[str, str] = {}
    if exc.retry_after is not None:
        headers["Retry-After"] = str(int(exc.retry_after))
        # Reset 默认等于 retry_after：客户端任选其一等待
        headers["RateLimit-Reset"] = str(int(exc.retry_after))
    if exc.limit is not None:
        headers["RateLimit-Limit"] = str(int(exc.limit))
    headers["RateLimit-Remaining"] = str(exc.remaining)
    return headers


class ModelCallError(AppError):
    """统一模型入口的调用失败（超时/上游错误），不直接暴露上游细节。"""

    code = "MODEL_CALL_FAILED"
    status = 502


# ---------- 全局异常处理器（Stage 3） ----------
# 唯一响应结构：{"code", "message", "requestId", "details"}；堆栈只进日志。


class ErrorEnvelope(BaseModel):
    """统一错误结构的 OpenAPI 声明：与异常处理器实际响应体逐字段一致。

    Agent 侧凭 /openapi.json 就能知道每个错误长什么样；字段名漂移由
    test_rate_limit_headers.py 锁住。
    """

    code: str
    message: str
    requestId: str
    details: Any | None = None


_ERR_DESCRIPTIONS: dict[int, str] = {
    400: "参数语义非法（BAD_REQUEST）",
    401: "未登录或令牌无效（UNAUTHORIZED）",
    403: "已登录但无权限（FORBIDDEN）",
    404: "资源不存在（NOT_FOUND）",
    409: "状态冲突（CONFLICT）",
    422: "请求参数校验失败（VALIDATION_ERROR）",
    429: "请求过于频繁或当日配额用尽（RATE_LIMITED，带 Retry-After/RateLimit-* 响应头）",
    500: "服务器内部错误（INTERNAL_ERROR）",
    502: "统一模型入口调用失败（MODEL_CALL_FAILED）",
}


def err_responses(*statuses: int) -> dict[int, dict[str, Any]]:
    """按状态码批量生成 OpenAPI responses 声明，供各 router 的 responses= 复用。

    用法：@router.post(..., responses=err_responses(401, 403, 422, 429))
    """
    return {
        s: {"description": _ERR_DESCRIPTIONS.get(s, f"HTTP {s}"), "model": ErrorEnvelope}
        for s in statuses
    }


def _error_response(status: int, code: str, message: str, details: Any = None) -> JSONResponse:
    content: dict[str, Any] = {
        "code": code,
        "message": message,
        "requestId": get_request_id(),
    }
    if details:
        content["details"] = details
    return JSONResponse(status_code=status, content=content)


def register_exception_handlers(application: FastAPI) -> None:
    """create_app() 唯一调用点，四类异常全部收敛到统一结构。"""

    @application.exception_handler(AppError)
    async def handle_app_error(request: Request, exc: AppError) -> JSONResponse:
        # 业务异常是"预期内错误"：warning 级别即可，details 过 redact 防手滑
        logger.warning(
            "业务异常",
            extra={"code": exc.code, "status": exc.status, "details": redact(exc.details)},
        )
        payload = exc.to_dict()
        payload["requestId"] = get_request_id()
        if not exc.details:  # 空 details 不出现在响应里，与其他处理器一致
            payload.pop("details")
        # 限流头族只挂 RateLimitError 分支：其他错误带限流头是语义污染
        headers = rate_limit_headers(exc) if isinstance(exc, RateLimitError) else None
        return JSONResponse(status_code=exc.status, content=payload, headers=headers)

    @application.exception_handler(RequestValidationError)
    async def handle_validation_error(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        # 边界校验失败（422）：errors() 里的 input 是客户端原始数据，必须 redact
        raw = exc.errors()
        details = [
            {"field": ".".join(str(loc) for loc in err.get("loc", [])), "msg": err.get("msg")}
            for err in raw
        ]
        logger.warning(
            "入参校验失败",
            extra={"count": len(raw), "details": redact(details)},
        )
        return _error_response(
            422,
            "VALIDATION_ERROR",
            f"请求参数校验失败：{details[0]['field']} {details[0]['msg']}" if details else "请求参数校验失败",
            details=details,
        )

    @application.exception_handler(StarletteHTTPException)
    async def handle_http_exception(
        request: Request, exc: StarletteHTTPException
    ) -> JSONResponse:
        # 框架抛的路由级错误（404 路由不存在 / 405 方法不对等），套统一结构
        code = "NOT_FOUND" if exc.status_code == 404 else f"HTTP_{exc.status_code}"
        message = {
            404: "资源不存在",
            405: "HTTP 方法不允许",
        }.get(exc.status_code) or str(exc.detail or "请求错误")
        return _error_response(exc.status_code, code, str(message))

    @application.exception_handler(Exception)
    async def handle_unexpected_error(request: Request, exc: Exception) -> JSONResponse:
        # 兜底 500：堆栈与内部细节只进日志，响应绝不回显
        logger.exception("未处理异常", extra={"exc_type": type(exc).__name__})
        return _error_response(
            500,
            "INTERNAL_ERROR",
            "服务器内部错误，请稍后重试或联系管理员并附上 requestId",
        )
