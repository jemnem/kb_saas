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
from fastapi.responses import FileResponse, Response
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.staticfiles import StaticFiles

from app.config import BASE_DIR, settings
from app.database import close_pool, get_pool, init_pool
from app.errors import register_exception_handlers
from app.llm_client import unified_embedding, unified_llm
from app.logging import configure_logging, get_logger
from app.mcp_server import McpAuthMiddleware, APP_VERSION, attach_registry, mcp_asgi_app, start_session_manager, stop_session_manager
from app.middleware import register_middleware
from app.rag_registry import RagRegistry
from app.repos import kb_repo
from app.routers.auth import router as auth_router
from app.routers.discovery import router as discovery_router
from app.routers.documents import router as documents_router
from app.routers.excerpts import router as excerpts_router
from app.routers.graph import router as graph_router
from app.routers.health import router as health_router
from app.routers.kb import router as kb_router
from app.routers.query import router as query_router
from app.routers.query import job_router as query_job_router
from app.repos import query_job_repo

logger = get_logger(__name__)

# prod 前端产物目录（vite build 输出，src/web/package.json 同仓构建）
_PROD_DIST = BASE_DIR / "src" / "web" / "dist"


def _is_frontend_route(path: str) -> bool:
    """SPA 前端路由白名单：/、/login（含子路径）、/kb（含子路径）、/developer（MVP6 Stage 3）。

    catch-all 只对这里返回 index.html——兜得越宽，SPA 假 200 复发面越大。
    """
    return (
        path == "/"
        or path == "/login"
        or path.startswith("/login/")
        or path == "/kb"
        or path.startswith("/kb/")
        or path == "/developer"
        or path.startswith("/developer/")
    )


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None]:
    """启动拉起资源、关闭逆序释放。异常时快速失败，不带病启动。"""
    configure_logging()
    logger.info(
        "应用启动",
        extra={"env": settings.app_env, "cors_origins": list(settings.cors_origins)},
    )

    await init_pool()
    # 重启扫尾（MVP6 Stage 6）：上进程遗留的 pending/running 查询 job 统一置
    # failed——后台任务随进程消失，重启后永远不会推进，不留 running 僵尸
    stale = await query_job_repo.fail_stale(get_pool())
    if stale:
        logger.warning("重启扫尾：中断的查询 job 已置 failed", extra={"count": stale})
    registry = RagRegistry(
        unified_llm,
        unified_embedding,
        working_dir=BASE_DIR / "data" / "rag_storage",
        # MVP7：建实例时按 workspace 查 kb.language 注入引擎抽取语言
        # （'zh' → 简体中文 / 'en' → English），仅缓存未命中时查一次库
        language_lookup=lambda ws: kb_repo.get_language_by_workspace(get_pool(), ws),
    )
    registry.start_reaper()
    app.state.registry = registry  # 依赖层经 deps 取，不设模块级全局
    attach_registry(registry)  # MCP 工具层桥接（mount 后 request.app 是子 app）
    # MCP session manager 显式拉起（Stage 4 最大坑：mount 不跑子 app lifespan）
    await start_session_manager()

    try:
        yield  # 此处之前是启动段，之后是关闭段
    finally:
        # 关闭段：uvicorn 已排空在途请求，这里只负责释放资源。
        # 逆序（Stage 4）：淘汰任务 → session manager → 实例 → 连接池
        logger.info("开始停机：释放资源")
        await registry.stop_reaper()
        await stop_session_manager()
        await registry.close_all()  # 内部 stop_reaper 幂等跳过
        await close_pool()
        logger.info("排空完成、实例已释放")


def _mount_prod_frontend(application: FastAPI) -> None:
    """prod：挂载 vite 构建产物 + 显式 catch-all（dev 不挂载，本地由 vite dev 服务前端）。

    - StaticFiles 只管 /assets/*（vite 构建的带哈希资产），必须先于 catch-all 注册；
    - catch-all 只对前端路由前缀（/、/login、/kb/）回 index.html，dist 内真实根级
      文件（如 /favicon.svg）回原文件，其余未知路径抛 404 走统一 JSON 错误结构
      ——这正是"未知路径不再回 HTML 壳"的假 200 修复；
    - 顺序是生死线：discovery/docs/openapi 等显式路由先于此处注册，否则被吞。
    """
    dist = _PROD_DIST
    dist_root = dist.resolve()

    application.mount(
        "/assets",
        StaticFiles(directory=dist / "assets", check_dir=False),
        name="spa_assets",
    )

    @application.get("/{full_path:path}", include_in_schema=False)
    async def spa_fallback(full_path: str) -> Response:
        # 前端路由前缀 → index.html（SPA 接管）
        if full_path == "" or _is_frontend_route("/" + full_path):
            return FileResponse(dist / "index.html", media_type="text/html")
        # dist 内真实存在的根级文件（favicon.svg 等 public/ 产物）→ 原样返回；
        # resolve 后必须仍在 dist 内，杜绝 ../ 路径穿越
        candidate = (dist / full_path).resolve()
        if candidate.is_file() and candidate.is_relative_to(dist_root):
            return FileResponse(candidate)
        # 其余未知路径 → 统一 JSON 404（全局异常处理器 StarletteHTTPException 分支）
        raise StarletteHTTPException(status_code=404)


# D9：PAT 的 OpenAPI 安全方案声明——Agent 读 /openapi.json 即知两种凭证形态
_SECURITY_SCHEMES = {
    "bearerAuth": {
        "type": "http",
        "scheme": "bearer",
        "bearerFormat": "JWT",
        "description": "登录获取的短时效 JWT（三段点分）",
    },
    "patBearer": {
        "type": "http",
        "scheme": "bearer",
        "description": "kb_ 前缀 PAT（开发者页生成，kb_ + 随机串，仅生成时明文可见一次）",
    },
}


def create_app() -> FastAPI:
    application = FastAPI(
        title="kb-saas",
        version=APP_VERSION,  # 与 MCP serverInfo.version 同源（Stage 4）
        lifespan=lifespan,
        # D9：/docs 线上保留（Swagger UI）；安全边界在鉴权/限流/配额而非文档保密
        docs_url="/docs",
        redoc_url=None,
    )
    # D9 收尾：securitySchemes 声明 JWT 与 PAT（kb_ 前缀）两种 Bearer 凭证
    _orig_openapi = application.openapi

    def _openapi_with_schemes():
        schema = _orig_openapi()
        if schema is not None:
            schema.setdefault("components", {})["securitySchemes"] = _SECURITY_SCHEMES
        return schema

    application.openapi = _openapi_with_schemes  # type: ignore[method-assign]

    # /mcp PAT 鉴权中间件（Stage 4）：先 add = 最内层，requestId 由外层
    # RequestLogMiddleware 先行设置，401 响应能带上 requestId
    application.add_middleware(McpAuthMiddleware)
    register_middleware(application)        # 内部按 requestId → 日志 → CORS 排序
    register_exception_handlers(application)
    # 静态发现层（/llms.txt、/robots.txt、/sitemap.xml）：必须先于任何 catch-all
    application.include_router(discovery_router)
    application.include_router(health_router)
    application.include_router(auth_router)
    application.include_router(kb_router)
    application.include_router(documents_router)
    application.include_router(excerpts_router)
    application.include_router(graph_router)
    application.include_router(query_router)
    application.include_router(query_job_router)
    # MCP 同进程挂载（Stage 4，D7）：必须先于 prod catch-all——先 mount 后注册的
    # catch-all 才不会把 /mcp 吞成 SPA 假 200；mount 不跑子 app lifespan，
    # session manager 由 lifespan 显式拉起/关闭
    application.mount("/mcp", mcp_asgi_app(), name="mcp")
    if settings.app_env == "prod":
        _mount_prod_frontend(application)
    return application


app = create_app()
