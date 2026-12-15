"""摘录路由（MVP2 片段收藏）：五接口，服务逻辑内联（无复杂业务规则不单开 service）。

职责边界（本阶段学习重点）：
- 模型层收紧：PATCH 只放行 title（extra="forbid"，含 content 在入口 422），
  不靠前端隐藏入口；
- 仓储层隔离：个人资产查询一律带 tenant_id + user_id 过滤（见 excerpt_repo）；
- 服务层回读防篡改：POST 只收消息引用，Markdown 由服务端按引用回读消息生成，
  不信任前端传内容——前端照单全收会产生脏快照。

引用定位约定：messages[].seq 是该消息在本次收藏选择中的顺序（仅用于排序与
展示），消息本身按 (session_id, msg_created_at) 精确定位回读。
边界：轮数 ≤ 50（引用 ≤ 100 条）/ 内容 ≤ 100KB / 收藏 ≤ 100 条/用户，
超限拒绝并提示拆分/清理。

PAT scope 贯通（MVP6 Stage 3）：写端点统一挂 require_scope_write，只读 PAT
403 INSUFFICIENT_SCOPE。本模块写端点清单（Stage 4 MCP 层复用同一判断）：
POST /kb/{kb_id}/excerpts（创建）、PATCH /kb/{kb_id}/excerpts/{excerpt_id}（改名）、
DELETE /kb/{kb_id}/excerpts/{excerpt_id}（删除）；列表/详情为只读不挂。
"""

from __future__ import annotations

import json
from datetime import datetime

from fastapi import APIRouter, Depends, Query, status
from pydantic import BaseModel, ConfigDict, Field

from app.auth.deps import CurrentUser, TenantScope, require_scope_write, tenant_workspace
from app.database import get_pool
from app.errors import BadRequestError, NotFoundError, err_responses
from app.repos import conversation_repo, excerpt_repo

router = APIRouter(prefix="/kb", tags=["excerpts"])

_MAX_REFS = 100  # 50 轮 × 一问一答两条消息
_MAX_CONTENT_BYTES = 100 * 1024
_MAX_EXCERPTS_PER_USER = 100
_DEFAULT_TITLE_PREFIX = "收藏"


class ExcerptMessageRef(BaseModel):
    session_id: str = Field(max_length=64)
    msg_created_at: datetime
    seq: int = Field(ge=0)


class ExcerptCreateIn(BaseModel):
    title: str | None = Field(default=None, max_length=120)
    messages: list[ExcerptMessageRef] = Field(min_length=1, max_length=_MAX_REFS)


class ExcerptPatchIn(BaseModel):
    """第一阶段仅允许 title（快照语义）。含 content 等额外字段由模型层 422。"""

    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1, max_length=120)


def _serialize(row, *, with_content: bool = True, source_session_title: str | None = None) -> dict:
    refs = row["source_msg_refs"]
    if isinstance(refs, str):  # asyncpg 的 JSONB 默认返回 str
        refs = json.loads(refs)
    out = {
        "id": str(row["id"]),
        "kb_id": str(row["kb_id"]),
        "title": row["title"],
        "source_session_id": row["source_session_id"],
        # 来源会话标题（D5）：会话已删除/非本人 → null → 前端显示"来源会话已删除"
        "source_session_title": source_session_title,
        "source_msg_refs": refs,
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }
    if with_content:
        out["content"] = row["content"]
    return out


def _build_markdown(messages: list) -> str:
    """按时间正序整合为 Markdown 快照（`## 用户 / ## 助手` 分节，方案二）。"""
    lines: list[str] = []
    for m in messages:
        lines += ["## " + ("用户" if m["role"] == "user" else "助手"), "", m["content"].strip(), ""]
    return "\n".join(lines).strip()


def _default_title(session_title: str) -> str:
    return f"{_DEFAULT_TITLE_PREFIX} · {session_title[:14]} · {datetime.now().strftime('%H:%M')}"


async def _readback_messages(
    pool, tenant_id: str, user_id: str, kb_id: str, refs: list[ExcerptMessageRef]
) -> list[dict]:
    """按引用回读消息并按时间正序排列。任一引用落空即拒绝（防脏快照）。

    会话按本人归属校验（MVP3 会话实体化）：非本人/不存在的会话与消息
    落空同样处理——统一"来源消息不存在或已变化"。
    """
    by_session: dict[str, list[ExcerptMessageRef]] = {}
    for ref in refs:
        by_session.setdefault(ref.session_id, []).append(ref)

    resolved: list[dict] = []
    for session_id, session_refs in by_session.items():
        conv_id = await conversation_repo.ensure_session(
            pool, tenant_id=tenant_id, user_id=user_id, kb_id=kb_id, session_id=session_id
        )
        rows = (
            await conversation_repo.list_messages(pool, conversation_id=conv_id, limit=200)
            if conv_id
            else []
        )
        by_created = {r["created_at"]: r for r in rows}
        for ref in session_refs:
            row = by_created.get(ref.msg_created_at)
            if row is None:
                raise BadRequestError("部分来源消息不存在或已变化，无法收藏")
            resolved.append(
                {
                    "role": row["role"],
                    "content": row["content"],
                    "created_at": row["created_at"],
                    "seq": ref.seq,
                }
            )
    # 时间正序整合（同刻按提交顺序）；datetime 带时区可直接比较
    resolved.sort(key=lambda m: (m["created_at"], m["seq"]))
    return resolved


@router.post(
    "/{kb_id}/excerpts",
    status_code=status.HTTP_201_CREATED,
    responses=err_responses(400, 401, 403, 422),
)
async def create_excerpt(
    body: ExcerptCreateIn,
    scope: TenantScope = Depends(tenant_workspace),
    _w: CurrentUser = Depends(require_scope_write),
) -> dict:
    """创建摘录：服务端按引用回读消息整合 Markdown，title 缺省自动生成。"""
    pool = get_pool()

    if await excerpt_repo.count_for_user(
        pool, tenant_id=scope.user.tenant_id, user_id=scope.user.id
    ) >= _MAX_EXCERPTS_PER_USER:
        raise BadRequestError(
            f"收藏数量已达上限（{_MAX_EXCERPTS_PER_USER} 条），请先清理收藏夹"
        )

    messages = await _readback_messages(
        pool, scope.user.tenant_id, scope.user.id, scope.kb_id, body.messages
    )
    content = _build_markdown(messages)
    if len(content.encode("utf-8")) > _MAX_CONTENT_BYTES:
        raise BadRequestError("摘录内容超过 100KB 上限，请拆分后收藏")

    # 会话标题 = 首条用户消息（与会话列表口径一致）；多来源会话时不归属单一来源
    first_user = next((m for m in messages if m["role"] == "user"), None)
    source_session_id = (
        body.messages[0].session_id
        if len({r.session_id for r in body.messages}) == 1
        else None
    )
    title = body.title or _default_title(
        first_user["content"].strip()[:60] if first_user else "未命名会话"
    )

    refs_payload = json.dumps(
        [
            {
                "msg_role": m["role"],
                "msg_created_at": m["created_at"].isoformat(),
                "seq": m["seq"],
            }
            for m in messages
        ],
        ensure_ascii=False,
    )
    row = await excerpt_repo.create(
        pool,
        tenant_id=scope.user.tenant_id,
        user_id=scope.user.id,
        kb_id=scope.kb_id,
        title=title,
        content=content,
        source_session_id=source_session_id,
        source_msg_refs=refs_payload,
    )
    return _serialize(row)


@router.get("/{kb_id}/excerpts", responses=err_responses(401, 403, 422))
async def list_excerpts(
    kb_id: str,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    scope: TenantScope = Depends(tenant_workspace),
) -> dict:
    """本人摘录分页列表（按更新时间倒序，不含正文快照）。"""
    pool = get_pool()
    rows, total = await excerpt_repo.list_page(
        pool,
        tenant_id=scope.user.tenant_id,
        user_id=scope.user.id,
        kb_id=scope.kb_id,
        limit=page_size,
        offset=(page - 1) * page_size,
    )
    # 来源会话标题批量解析（D5：会话已删除 → None → 前端显示"来源会话已删除"）
    session_ids = [str(r["source_session_id"]) for r in rows if r["source_session_id"]]
    session_titles = await conversation_repo.get_session_titles(
        pool,
        tenant_id=scope.user.tenant_id,
        user_id=scope.user.id,
        session_ids=session_ids,
    )
    return {
        "items": [
            {
                "id": str(r["id"]),
                "title": r["title"],
                "source_session_id": r["source_session_id"],
                "source_session_title": session_titles.get(str(r["source_session_id"]))
                if r["source_session_id"]
                else None,
                "content_chars": r["content_chars"],
                "created_at": r["created_at"],
                "updated_at": r["updated_at"],
            }
            for r in rows
        ],
        "total": total,
        "page": page,
        "page_size": page_size,
    }


@router.get("/{kb_id}/excerpts/{excerpt_id}", responses=err_responses(401, 403, 404))
async def get_excerpt(
    excerpt_id: str,
    scope: TenantScope = Depends(tenant_workspace),
) -> dict:
    """摘录详情（只读快照）。他人的摘录按不存在处理（404，不暴露存在性）。"""
    row = await excerpt_repo.get(
        get_pool(),
        tenant_id=scope.user.tenant_id,
        user_id=scope.user.id,
        excerpt_id=excerpt_id,
    )
    if row is None:
        raise NotFoundError("摘录不存在")
    source_title = None
    if row["source_session_id"]:
        source_title = await conversation_repo.get_session_title(
            get_pool(),
            tenant_id=scope.user.tenant_id,
            user_id=scope.user.id,
            session_id=str(row["source_session_id"]),
        )
    return _serialize(row, source_session_title=source_title)


@router.patch(
    "/{kb_id}/excerpts/{excerpt_id}",
    responses=err_responses(401, 403, 404, 422),
)
async def rename_excerpt(
    excerpt_id: str,
    body: ExcerptPatchIn,
    scope: TenantScope = Depends(tenant_workspace),
    _w: CurrentUser = Depends(require_scope_write),
) -> dict:
    """重命名（仅 title；content 不可改——快照语义，模型层入口拦截）。"""
    row = await excerpt_repo.update_title(
        get_pool(),
        tenant_id=scope.user.tenant_id,
        user_id=scope.user.id,
        excerpt_id=excerpt_id,
        title=body.title,
    )
    if row is None:
        raise NotFoundError("摘录不存在")
    return _serialize(row)


@router.delete(
    "/{kb_id}/excerpts/{excerpt_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=err_responses(401, 403, 404),
)
async def delete_excerpt(
    excerpt_id: str,
    scope: TenantScope = Depends(tenant_workspace),
    _w: CurrentUser = Depends(require_scope_write),
) -> None:
    """删除摘录（不可恢复）。删除来源会话不影响摘录（解耦设计）。"""
    deleted = await excerpt_repo.delete(
        get_pool(),
        tenant_id=scope.user.tenant_id,
        user_id=scope.user.id,
        excerpt_id=excerpt_id,
    )
    if not deleted:
        raise NotFoundError("摘录不存在")
