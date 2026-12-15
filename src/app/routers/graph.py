"""图谱路由（MVP3 功能二）：三个只读接口。

权限沿用 tenant_workspace；不调用大模型、不计配额。实体名走查询参数
（名称里可能有 / # 等字符，不能进路径）。知识库为空时返回空数组（前端空态）。
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query

from app.auth.deps import TenantScope, tenant_workspace
from app.database import get_pool
from app.deps import get_registry
from app.errors import err_responses
from app.rag_registry import RagRegistry
from app.services import graph_service

router = APIRouter(prefix="/kb", tags=["graph"])


@router.get(
    "/{kb_id}/graph/overview",
    responses=err_responses(401, 403, 422),
)
async def graph_overview(
    limit: int = Query(default=10, ge=1, le=1000, description="总览实体数（默认按复合权重 Top 10）"),
    doc: str | None = Query(None, max_length=512, description="文档路径原文精确匹配；提供时进入按文档入口模式"),
    scope: TenantScope = Depends(tenant_workspace),
    registry: RagRegistry = Depends(get_registry),
) -> dict:
    """总览：默认按复合权重（二跳域宽 → 链长 → 关联度）取前 N；doc 模式按文档取实体 + 跨文档边界邻居。"""
    rag = await registry.get(scope.workspace)
    return await graph_service.overview(rag, get_pool(), scope.workspace, limit, doc)


@router.get(
    "/{kb_id}/graph/expand",
    responses=err_responses(401, 403, 422),
)
async def graph_expand(
    label: str = Query(min_length=1, max_length=512, description="实体名（原文精确匹配）"),
    depth: int = Query(default=1, ge=1, le=3, description="BFS 跳数；前端「N 层」含目标计数，跳数=N-1。depth≥2 时后端按每个一跳邻居 8 个后代配额分流"),
    limit: int = Query(default=100, ge=1, le=1000),
    scope: TenantScope = Depends(tenant_workspace),
    registry: RagRegistry = Depends(get_registry),
) -> dict:
    """展开某实体的邻居子图。"""
    rag = await registry.get(scope.workspace)
    return await graph_service.expand(
        rag, get_pool(), scope.workspace, label, depth, limit
    )


@router.get(
    "/{kb_id}/graph/search",
    responses=err_responses(401, 403, 422),
)
async def graph_search(
    q: str = Query(min_length=1, max_length=512, description="搜索词"),
    limit: int = Query(default=20, ge=1, le=100),
    scope: TenantScope = Depends(tenant_workspace),
    registry: RagRegistry = Depends(get_registry),
) -> dict:
    """实体名称模糊搜索，只返回名称列表（按相关度排序）。"""
    rag = await registry.get(scope.workspace)
    labels = await graph_service.search(rag, q, limit)
    return {"labels": labels}
