"""知识库路由：创建（admin）/ 列表 / 删除（admin）。

规则：
- 控制器只做"解析请求 → 调依赖/服务 → 格式化响应"，不写业务规则、不碰 SQL。
- 权限：建库/删库需要 admin 及以上（require_role 等级制）；列表任何角色可看。
- 归属校验交给 tenant_workspace 依赖：workspace 从 kb 行读出并验证归属，
  控制器拿到的 TenantScope 天然是"已授权"的，不需要再判一遍。
- workspace 不出现在任何响应里：它是引擎存储命名空间，属内部实现细节。
- PAT scope 贯通（MVP6 Stage 3）：写端点统一挂 require_scope_write，只读 PAT
  403 INSUFFICIENT_SCOPE。本模块写端点清单（Stage 4 MCP 层复用同一判断）：
  POST /kb、DELETE /kb/{kb_id}；GET /kb 为只读不挂。
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, status
from pydantic import BaseModel, Field

from app.auth.deps import CurrentUser, TenantScope, current_user, require_role, require_scope_write, tenant_workspace
from app.database import get_pool
from app.deps import get_registry
from app.errors import err_responses
from app.rag_registry import RagRegistry
from app.services import kb_service

router = APIRouter(prefix="/kb", tags=["kb"])


# ---------- 请求/响应模型（边界校验只在这里做） ----------


class KBCreateIn(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    # MVP7：抽取语言为 KB 级属性，建库时强制显式选择（无默认值），建后不可改
    language: Literal["zh", "en"]


class KBOut(BaseModel):
    id: str
    name: str
    language: str
    created_at: datetime


# ---------- 接口 ----------


@router.post(
    "",
    response_model=KBOut,
    status_code=status.HTTP_201_CREATED,
    responses=err_responses(400, 401, 403, 409, 422),
)
async def create_kb(
    body: KBCreateIn,
    user: CurrentUser = Depends(require_role("admin")),
    _w: CurrentUser = Depends(require_scope_write),
) -> KBOut:
    """创建知识库。admin/owner 可建，member/viewer 403；language 必填（MVP7）。"""
    kb = await kb_service.create_kb(
        get_pool(), tenant_id=user.tenant_id, name=body.name, language=body.language
    )
    return KBOut(
        id=str(kb["id"]), name=kb["name"], language=kb["language"], created_at=kb["created_at"]
    )


@router.get("", response_model=list[KBOut], responses=err_responses(401))
async def list_kbs(user: CurrentUser = Depends(current_user)) -> list[KBOut]:
    """列出当前租户的全部知识库（按创建时间正序）。"""
    rows = await kb_service.list_kbs(get_pool(), tenant_id=user.tenant_id)
    return [
        KBOut(
            id=str(row["id"]), name=row["name"], language=row["language"],
            created_at=row["created_at"],
        )
        for row in rows
    ]


@router.delete(
    "/{kb_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=err_responses(401, 403, 404),
)
async def delete_kb(
    scope: TenantScope = Depends(tenant_workspace),
    _admin: CurrentUser = Depends(require_role("admin")),
    _w: CurrentUser = Depends(require_scope_write),
    registry: RagRegistry = Depends(get_registry),
) -> None:
    """删除知识库：先清引擎存储再删业务行。非本人租户在依赖层就被 403 挡掉。"""
    await kb_service.delete_kb(
        registry,
        get_pool(),
        workspace=scope.workspace,
        kb_id=scope.kb_id,
    )
