"""健康检查路由（Stage 3）：/health 活着，/ready 就绪。

规则：
- /health 纯 liveness：不碰任何资源，进程活着就 200——给容器探活用。
- /ready 就绪探针：DB 连通 + 注册表可用才 200，否则 503——给负载均衡摘流量用。
  探针自身失败绝不能抛 500（500 会被误判为"崩溃"而不是"未就绪"）。
- 探针不做鉴权：它们必须可以被任何探针调用方访问。
"""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from app.config import settings
from app.database import check_db, get_pool
from app.logging import get_logger

logger = get_logger(__name__)
router = APIRouter(tags=["health"])


@router.get("/health")
async def health() -> dict:
    return {"status": "ok", "env": settings.app_env}


@router.get("/ready")
async def ready(request: Request) -> JSONResponse:
    # 逐项探测：任何一项失败都返回 503 + 原因，方便运维一眼定位
    checks: dict[str, bool] = {"db": False, "registry": False}

    try:
        get_pool()  # 池未初始化会抛 RuntimeError
        checks["db"] = await check_db()
    except Exception as exc:
        logger.warning("就绪探针 DB 检查失败", extra={"exc_type": type(exc).__name__})

    checks["registry"] = getattr(request.app.state, "registry", None) is not None

    if all(checks.values()):
        return JSONResponse(status_code=200, content={"status": "ready", "checks": checks})
    return JSONResponse(
        status_code=503,
        content={"status": "unavailable", "checks": checks},
    )
