"""公共依赖——路由用 Depends 声明所需资源，不直接摸 request.app.state。

规则：
- 依赖只做"取资源"这一件事，不做校验、不抛 AppError 之外的异常。
- Stage 4 的认证依赖（取当前用户、取租户）也注册在这里，保持单一入口。
"""

from __future__ import annotations

from fastapi import Request

from app.logging import get_request_id as _get_request_id
from app.rag_registry import RagRegistry


def get_registry(request: Request) -> RagRegistry:
    """从 app.state 取实例注册表；lifespan 保证路由可用时它一定存在。"""
    registry: RagRegistry | None = getattr(request.app.state, "registry", None)
    if registry is None:
        raise RuntimeError("实例注册表未初始化（lifespan 启动段未执行或失败）")
    return registry


def get_request_id() -> str:
    """路由内取当前请求的 requestId（放进响应或日志用）。"""
    return _get_request_id()
