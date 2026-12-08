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


class ConflictError(AppError):
    """状态冲突：重名、重复创建、非法状态迁移。"""

    code = "CONFLICT"
    status = 409


class RateLimitError(AppError):
    """配额或并发超限，客户端应退避重试。"""

    code = "RATE_LIMITED"
    status = 429


class ModelCallError(AppError):
    """统一模型入口的调用失败（超时/上游错误），不直接暴露上游细节。"""

    code = "MODEL_CALL_FAILED"
    status = 502
