"""文档路由：上传入库 / 列表 / 状态查询。

规则：
- 上传收 multipart（UploadFile），文件字节只进内存（MVP 10MB 上限可控），
  不落盘——文本提取后交给引擎，原文持久化属后续对象存储阶段。
- 状态接口嵌在 /kb/{kb_id}/documents/{doc_id}/status 下而非文档清单里的
  扁平 /documents/{id}/status：doc_id 是文件名哈希，不带 kb 无法证明归属，
  复用 tenant_workspace 依赖才有多租户防线（安全性优先于路径风格）。
- 控制器零业务规则：校验/编排/判重全在 doc_service。
- PAT scope 贯通（MVP6 Stage 3）：写端点统一挂 require_scope_write，只读 PAT
  403 INSUFFICIENT_SCOPE。本模块写端点清单（Stage 4 MCP 层复用同一判断）：
  POST /kb/{kb_id}/documents（上传）、PATCH /kb/{kb_id}/documents/{doc_id}/meta、
  DELETE /kb/{kb_id}/documents/{doc_id}；列文档/状态/流水线为只读不挂。
"""

from __future__ import annotations

import asyncpg

from fastapi import APIRouter, Depends, File, Response, UploadFile, status
from lightrag.kg.shared_storage import get_namespace_data
from pydantic import BaseModel, ConfigDict

from app.auth.deps import CurrentUser, TenantScope, require_scope_write, tenant_workspace
from app.config import settings
from app.database import get_pool
from app.deps import get_registry
from app.errors import NotFoundError, err_responses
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
    display_name: str | None = None
    description: str | None = None
    created_at: str
    updated_at: str


class DocMetaPatchIn(BaseModel):
    """显示名/描述部分更新。字段未出现 = 保持现值；显式 null/空串 = 清除。"""

    model_config = ConfigDict(extra="forbid")

    display_name: str | None = None
    description: str | None = None


class DocMetaOut(BaseModel):
    id: str
    display_name: str | None
    description: str | None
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


class PipelineOut(BaseModel):
    """workspace 级流水线动态（LightRAG pipeline_status 透出，供进度详情展示）。

    引擎不记录逐文档的百分比进度；这里给的是当前流水线的阶段快照：
    busy + 批次计数 + 最新动态消息 + 历史消息尾部。
    """

    busy: bool
    job_name: str
    docs: int
    batchs: int
    cur_batch: int
    latest_message: str
    history_messages: list[str]


# ---------- 接口 ----------


@router.post(
    "/{kb_id}/documents",
    response_model=UploadOut,
    responses=err_responses(400, 401, 403, 422, 429),
)
async def upload_document(
    scope: TenantScope = Depends(tenant_workspace),
    _w: CurrentUser = Depends(require_scope_write),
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


@router.get(
    "/{kb_id}/documents",
    response_model=list[DocListItem],
    responses=err_responses(401, 403),
)
async def list_documents(
    scope: TenantScope = Depends(tenant_workspace),
    registry: RagRegistry = Depends(get_registry),
    pool: asyncpg.Pool = Depends(get_pool),
) -> list[DocListItem]:
    """文档列表（引擎状态表直读 + doc_meta 业务元数据合并，按创建时间倒序）。"""
    rows = await doc_service.list_documents(
        registry, pool, workspace=scope.workspace, kb_id=scope.kb_id
    )
    return [DocListItem(**row) for row in rows]


@router.patch(
    "/{kb_id}/documents/{doc_id}/meta",
    response_model=DocMetaOut,
    responses=err_responses(401, 403, 404, 422),
)
async def patch_document_meta(
    doc_id: str,
    body: DocMetaPatchIn,
    scope: TenantScope = Depends(tenant_workspace),
    _w: CurrentUser = Depends(require_scope_write),
    registry: RagRegistry = Depends(get_registry),
    pool: asyncpg.Pool = Depends(get_pool),
) -> DocMetaOut:
    """更新文档显示名/描述（业务层元数据，不动引擎、不触发重解析）。"""
    patch = {k: getattr(body, k) for k in body.model_fields_set}
    result = await doc_service.patch_document_meta(
        registry,
        pool,
        workspace=scope.workspace,
        kb_id=scope.kb_id,
        tenant_id=scope.user.tenant_id,
        user_id=scope.user.id,
        doc_id=doc_id,
        patch=patch,
    )
    if result is None:
        raise NotFoundError("文档不存在")
    return DocMetaOut(**result)


@router.get(
    "/{kb_id}/documents/{doc_id}/status",
    response_model=DocStatusOut,
    responses=err_responses(401, 403, 404),
)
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


@router.get(
    "/{kb_id}/documents/pipeline",
    response_model=PipelineOut,
    responses=err_responses(401, 403),
)
async def get_pipeline_dynamic(
    scope: TenantScope = Depends(tenant_workspace),
    registry: RagRegistry = Depends(get_registry),
) -> PipelineOut:
    """workspace 级流水线动态：供前端进度详情页展示"引擎此刻在干什么"。

    先拿引擎实例——LightRAG 初始化时才会创建该 workspace 的
    pipeline_status 命名空间（幂等），避免读未初始化的共享数据。
    history_messages 全量返回：引擎侧有 5000 条上限原地裁剪兜底，
    超长任务最旧日志会物理消失，属引擎行为。
    """
    await registry.get(scope.workspace)
    ps = await get_namespace_data("pipeline_status", workspace=scope.workspace)
    history = list(ps.get("history_messages", []))
    return PipelineOut(
        busy=bool(ps.get("busy", False)),
        job_name=str(ps.get("job_name", "-")),
        docs=int(ps.get("docs", 0) or 0),
        batchs=int(ps.get("batchs", 0) or 0),
        cur_batch=int(ps.get("cur_batch", 0) or 0),
        latest_message=str(ps.get("latest_message", "")),
        history_messages=history,
    )


@router.delete(
    "/{kb_id}/documents/{doc_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=err_responses(401, 403, 404, 409),
)
async def delete_document(
    doc_id: str,
    scope: TenantScope = Depends(tenant_workspace),
    _w: CurrentUser = Depends(require_scope_write),
    registry: RagRegistry = Depends(get_registry),
) -> None:
    """删除文档：引擎同步清理 chunk/向量/图，共享实体按引用重建；doc_meta 一并清理。"""
    result = await doc_service.delete_document(
        registry, get_pool(), workspace=scope.workspace, kb_id=scope.kb_id, doc_id=doc_id
    )
    if result is None:
        raise NotFoundError("文档不存在")
