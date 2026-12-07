"""应用入口（Stage 1：最小可运行 + /health）。

启动方式一（项目根目录，推荐）：
    /Users/jeminem/miniconda3/envs/kb-saas/bin/uvicorn app.main:app --reload --app-dir src

启动方式二（直接跑本文件，任意目录均可）：
    /Users/jeminem/miniconda3/envs/kb-saas/bin/python src/app/main.py
"""

from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI

from app.config import settings


def create_app() -> FastAPI:
    application = FastAPI(title="kb-saas", version="0.1.0")

    @application.get("/health")
    async def health() -> dict:
        # Stage 1 只证明进程活着；就绪检查 /ready 在 Stage 3
        return {"status": "ok", "env": settings.app_env}

    return application


app = create_app()


if __name__ == "__main__":
    import sys

    import uvicorn

    # 直接跑本文件时，把 src/ 加入模块搜索路径，保证 app 包可被导入
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    uvicorn.run("app.main:app", host=settings.host, port=settings.port, reload=True)
