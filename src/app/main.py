"""应用工厂与生命周期（Stage 3：骨架与基础设施）。

规则：
- create_app() 是唯一的装配点：中间件、异常处理器、路由都在这里集中注册，
  路由模块零散 import app 会绕过工厂，禁止。
- lifespan 是全进程资源的唯一管理者：启动顺序 = 日志 → 连接池 → 实例注册表
  → 空闲淘汰任务；关闭顺序严格逆序（淘汰任务 → 实例 → 连接池）。
- 优雅停机分工：uvicorn 收到 SIGINT/SIGTERM 先停止接新连接并排空在途请求
  （摘流量），排空完成后才进入 lifespan 关闭段做资源释放——本模块只管后者。
- 资源挂在 app.state 上，路由/依赖通过 deps 取，禁止模块级全局变量持有
  连接池或注册表（测试/多进程下会串）。

启动方式（项目根目录，推荐）：
    /Users/jeminem/miniconda3/envs/kb-saas/bin/uvicorn app.main:app --app-dir src
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.config import BASE_DIR, settings
from app.database import close_pool, init_pool
from app.errors import register_exception_handlers
from app.llm_client import unified_embedding, unified_llm
from app.logging import configure_logging, get_logger
from app.middleware import register_middleware
from app.rag_registry import RagRegistry
from app.routers.auth import router as auth_router
from app.routers.documents import router as documents_router
from app.routers.excerpts import router as excerpts_router
from app.routers.graph import router as graph_router
from app.routers.health import router as health_router
from app.routers.kb import router as kb_router
from app.routers.query import router as query_router

logger = get_logger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None]:
    """启动拉起资源、关闭逆序释放。异常时快速失败，不带病启动。"""
    configure_logging()
    logger.info(
        "应用启动",
        extra={"env": settings.app_env, "cors_origins": list(settings.cors_origins)},
    )

    await init_pool()
    registry = RagRegistry(
        unified_llm,
        unified_embedding,
        working_dir=BASE_DIR / "data" / "rag_storage",
    )
    registry.start_reaper()
    app.state.registry = registry  # 依赖层经 deps 取，不设模块级全局

    try:
        yield  # 此处之前是启动段，之后是关闭段
    finally:
        # 关闭段：uvicorn 已排空在途请求，这里只负责释放资源
        logger.info("开始停机：释放资源")
        await registry.close_all()
        await close_pool()
        logger.info("排空完成、实例已释放")


def create_app() -> FastAPI:
    application = FastAPI(
        title="kb-saas",
        version="0.1.0",
        lifespan=lifespan,
        docs_url=None if settings.app_env == "prod" else "/docs",
        redoc_url=None,
    )
    register_middleware(application)        # 内部按 requestId → 日志 → CORS 排序
    register_exception_handlers(application)
    application.include_router(health_router)
    application.include_router(auth_router)
    application.include_router(kb_router)
    application.include_router(documents_router)
    application.include_router(excerpts_router)
    application.include_router(graph_router)
    application.include_router(query_router)
    return application


app = create_app()
