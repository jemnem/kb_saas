"""文档路由：上传入库 / 列表 / 状态查询。

规则：
- 上传收 multipart（UploadFile），文件字节只进内存（MVP 10MB 上限可控），
  不落盘——文本提取后交给引擎，原文持久化属后续对象存储阶段。
- 状态接口嵌在 /kb/{kb_id}/documents/{doc_id}/status 下而非文档清单里的
  扁平 /documents/{id}/status：doc_id 是文件名哈希，不带 kb 无法证明归属，
  复用 tenant_workspace 依赖才有多租户防线（安全性优先于路径风格）。
- 控制器零业务规则：校验/编排/判重全在 doc_service。
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, File, Response, UploadFile, status
from pydantic import BaseModel

from app.auth.deps import TenantScope, tenant_workspace
from app.config import settings
from app.database import get_pool
from app.deps import get_registry
from app.errors import NotFoundError
from app.rag_registry import RagRegistry
from app.ratelimit import enforce_rate_limit
from app.services import doc_service, quota_service

router = APIRouter(prefix="/kb", tags=["documents"])


# ---------- 响应模型 ----------


class UploadOut(BaseModel):
    id: str
    status: str
    file_path: str | None = None
    duplicate: bool


class DocListItem(BaseModel):
    id: str
    status: str
    file_path: str | None
    created_at: str
    updated_at: str


class DocStatusOut(BaseModel):
    id: str
    status: str
    file_path: str | None
    content_length: int | None
    content_summary: str | None
    chunks_count: int | None
    error_msg: str | None
    created_at: str
    updated_at: str


# ---------- 接口 ----------


@router.post("/{kb_id}/documents", response_model=UploadOut)
async def upload_document(
    scope: TenantScope = Depends(tenant_workspace),
    file: UploadFile = File(...),
    registry: RagRegistry = Depends(get_registry),
) -> UploadOut:
    """上传文档入库。同名文档已存在时幂等返回现状（duplicate=true）。"""
    data = await file.read()
    # 网关侧防线：先限突发（429），再判日配额（429）——都挡在 LLM 花费之前
    await enforce_rate_limit(
        get_pool(),
        scope.user.tenant_id,
        "upload",
        per_minute=settings.rate_limit_upload_per_minute,
    )
    await quota_service.check_and_consume(
        get_pool(), tenant_id=scope.user.tenant_id, user_id=scope.user.id, kind="upload"
    )
    result = await doc_service.upload_document(
        registry,
        workspace=scope.workspace,
        filename=file.filename or "",
        data=data,
    )
    return UploadOut(**result)


@router.get("/{kb_id}/documents", response_model=list[DocListItem])
async def list_documents(
    scope: TenantScope = Depends(tenant_workspace),
    registry: RagRegistry = Depends(get_registry),
) -> list[DocListItem]:
    """文档列表（引擎状态表直读，按创建时间倒序）。"""
    rows = await doc_service.list_documents(registry, workspace=scope.workspace)
    return [DocListItem(**row) for row in rows]


@router.get("/{kb_id}/documents/{doc_id}/status", response_model=DocStatusOut)
async def get_document_status(
    doc_id: str,
    scope: TenantScope = Depends(tenant_workspace),
    registry: RagRegistry = Depends(get_registry),
) -> DocStatusOut:
    """轮询文档处理状态：pending/processing → processed/failed。"""
    status = await doc_service.get_document_status(
        registry, workspace=scope.workspace, doc_id=doc_id
    )
    if status is None:
        raise NotFoundError("文档不存在")
    return DocStatusOut(**status)


@router.delete("/{kb_id}/documents/{doc_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_document(
    doc_id: str,
    scope: TenantScope = Depends(tenant_workspace),
    registry: RagRegistry = Depends(get_registry),
) -> None:
    """删除文档：引擎同步清理 chunk/向量/图，共享实体按引用重建。"""
    result = await doc_service.delete_document(
        registry, get_pool(), workspace=scope.workspace, doc_id=doc_id
    )
    if result is None:
        raise NotFoundError("文档不存在")
