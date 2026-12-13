"""文档业务规则：上传入库编排 / 列表 / 状态查询。

规则：
- 状态事实源是引擎（LIGHTRAG_DOC_STATUS 表），业务表不冗余存状态：
  状态由引擎流水线持续推进（pending → processing → processed/failed），
  业务表存一份必然漂移，轮询直接读引擎。
- 幂等键 = 文件名哈希。引擎对带文件名的上传固定 doc_id = mdhash(文件名)，
  同名记录无论什么状态都判重——本服务在入队前先查一次：存在即跳过入库
  直接返回现状（处理中重传、完成后重传都是幂等的，状态没推进就不重排）。
- 入队很快（只写状态行），真正的实体抽取要调 LLM（分钟级），作为后台任务
  跑且整段包在 registry.busy 里：不标 busy 会被空闲淘汰中途回收实例。
- failed 不是终点的终点：重试路径 = 先删后传（删除见 doc_service.delete），
  引擎对同名判重不会自动重排 failed 文档。
"""

from __future__ import annotations

import asyncio
import io
from pathlib import Path

from lightrag import LightRAG
from lightrag.base import DocStatus
from lightrag.utils import compute_mdhash_id

from app.errors import BadRequestError, ConflictError
from app.logging import get_logger
from app.rag_registry import RagRegistry
from app.repos import doc_meta_repo

logger = get_logger(__name__)

_ALLOWED_SUFFIXES = {".txt", ".md", ".pdf"}
_MAX_FILE_BYTES = 10 * 1024 * 1024  # 10MB（MVP 上限）
_LIST_PAGE_LIMIT = 200  # 单次列出上限（MVP 不做真分页）


def _status_value(status: DocStatus | str) -> str:
    """PG 实现返回的状态有时是裸字符串有时是枚举，统一取字面值。"""
    return status.value if isinstance(status, DocStatus) else str(status)


def _doc_field(doc: dict | object, name: str, default=None):
    """引擎状态查询的返回类型不稳定：aget_docs_by_ids 给原始 dict 行，
    get_docs_by_track_id 给 dataclass 对象——读写统一走这里。"""
    if isinstance(doc, dict):
        return doc.get(name, default)
    return getattr(doc, name, default)


# ---------- 上传 ----------


def _extract_text(filename: str, data: bytes) -> str:
    """按扩展名提取文本：txt/md 直接解码，pdf 用 pypdf 逐页抽取。"""
    suffix = Path(filename).suffix.lower()
    if suffix == ".pdf":
        from pypdf import PdfReader

        reader = PdfReader(io.BytesIO(data))
        return "\n".join(page.extract_text() or "" for page in reader.pages)
    return data.decode("utf-8", errors="replace")


async def upload_document(
    registry: RagRegistry, *, workspace: str, filename: str, data: bytes
) -> dict:
    """上传编排：校验 → 提文本 → 幂等查重 → 入队 → 触发后台处理。

    返回 {"id", "status", "file_path", "duplicate"}；duplicate=True 表示
    命中同名文档，本次未重复入库。
    """
    basename = Path(filename.strip()).name
    if not basename:
        raise BadRequestError("文件名不能为空")
    if Path(basename).suffix.lower() not in _ALLOWED_SUFFIXES:
        raise BadRequestError(
            f"不支持的文件类型，仅允许 {sorted(_ALLOWED_SUFFIXES)}"
        )
    if len(data) == 0:
        raise BadRequestError("文件内容为空")
    if len(data) > _MAX_FILE_BYTES:
        raise BadRequestError(f"文件超过 {_MAX_FILE_BYTES // 1024 // 1024}MB 上限")

    text = _extract_text(basename, data)
    if not text.strip():
        raise BadRequestError("未能从文件中提取到文本内容")

    rag = await registry.get(workspace)
    # 引擎对已知文件名的 doc_id 就是 mdhash(basename)：同名即同一文档
    doc_id = compute_mdhash_id(basename, prefix="doc-")
    existing = await rag.aget_docs_by_ids([doc_id])
    if existing:
        found = existing[doc_id]
        status_str = _status_value(_doc_field(found, "status", "pending"))
        logger.info(
            "文档重复上传，跳过入库",
            extra={"workspace": workspace, "doc_id": doc_id, "status": status_str},
        )
        return {
            "id": doc_id,
            "status": status_str,
            "file_path": _doc_field(found, "file_path"),
            "duplicate": True,
        }

    track_id = await rag.apipeline_enqueue_documents(
        input=[text], file_paths=[basename]
    )
    asyncio.create_task(_process_in_background(registry, workspace, rag))

    # 幂等窗口兜底：并发同名上传时引擎判重会给出空 track，
    # 回读 doc_id 拿胜者的状态行；仍读不到说明状态行尚未落库（极端竞态）
    docs = await rag.aget_docs_by_track_id(track_id) or await rag.aget_docs_by_ids(
        [doc_id]
    )
    found = docs.get(doc_id) if doc_id in docs else None
    status_value = (
        _status_value(_doc_field(found, "status", DocStatus.PENDING.value))
        if found is not None
        else DocStatus.PENDING.value
    )
    logger.info(
        "文档已入队",
        extra={
            "workspace": workspace,
            "doc_id": doc_id,
            "track_id": track_id,
            "status": status_value,
        },
    )
    return {
        "id": doc_id,
        "status": status_value,
        "file_path": basename,
        "duplicate": False,
    }


# ---------- 删除 ----------


async def delete_document(
    registry: RagRegistry,
    pool: asyncpg.Pool,
    *,
    workspace: str,
    kb_id: str,
    doc_id: str,
) -> dict | None:
    """删除文档编排：预检 → 引擎同步删除 → 结果分流 → 清 query 答案缓存。

    引擎护栏（lightrag-hku==1.5.8）：
    - 共享实体按引用重建——被别的文档 chunk 引用的实体不会误删，删完
      从剩余文档的抽取缓存重算归属；无缓存可用的存留 chunk 会重调 LLM。
    - 删除中途失败（如 LLM 重算挂掉）：文档留在 DELETING 状态，
      再次调用本方法即显式重试（引擎流水线会接着推进）。
    - delete_llm_cache=True：抽取缓存一并清掉，避免残留缓存污染同名重传。

    返回 None 表示文档不存在（404）；否则返回引擎删除摘要。
    """
    rag = await registry.get(workspace)
    docs = await rag.aget_docs_by_ids([doc_id])
    if doc_id not in docs:
        return None

    async with registry.busy(workspace):
        result = await rag.adelete_by_doc_id(doc_id, delete_llm_cache=True)

    status = result.status
    if status == "not_found":
        # 预检后竞态（并发删）：按 404 语义返回
        return None
    if status == "not_allowed":
        # 引擎流水线正被入库等非删除任务占用，拒绝并发图操作
        raise ConflictError("引擎正在处理其他任务，请稍后重试删除")
    if status == "fail":
        # 文档已标 DELETING，重试 = 用户再调一次删除接口
        raise ConflictError(f"删除未完成，文档已进入待重试状态：{result.message}")

    # 清 workspace 的 query 答案缓存：引擎 query 缓存按问题文本做 key、
    # 行内无 doc_id，无法按文档反查（源码 _REFERENCE_CARRYING_CACHE_TYPES
    # 仅含 "extract"）——不清会让已删内容经同句/相似问命中删除前答案。
    # 只清 query 类：extract 缓存是删除护栏与重建的依赖，清了会重烧账单。
    await pool.execute(
        "DELETE FROM lightrag_llm_cache WHERE workspace=$1 AND cache_type='query'",
        workspace,
    )
    # 同步清业务元数据：重传同名文件（doc_id 相同）不应继承旧显示名/描述
    await doc_meta_repo.delete(pool, kb_id=kb_id, doc_id=doc_id)
    logger.info(
        "文档已删除",
        extra={"workspace": workspace, "doc_id": doc_id, "detail": result.message},
    )
    return {"id": doc_id, "message": result.message, "file_path": result.file_path}


async def _process_in_background(
    registry: RagRegistry, workspace: str, rag: LightRAG
) -> None:
    """后台驱动引擎流水线。整段持有 busy：抽取是分钟级 LLM 调用，
    空闲淘汰（默认 5 分钟）会把不标 busy 的实例 finalize 掉。"""
    try:
        async with registry.busy(workspace):
            await rag.apipeline_process_enqueue_documents()
    except Exception:
        logger.exception("后台入库流水线异常", extra={"workspace": workspace})


# ---------- 列表 / 状态 ----------


async def list_documents(
    registry: RagRegistry, pool: asyncpg.Pool, *, workspace: str, kb_id: str
) -> list[dict]:
    """列出该 workspace 全部文档（引擎状态表直读，按创建时间倒序）。

    业务元数据（display_name/description）从 doc_meta 合并：meta 缺失时为
    None，前端回落展示引擎原文件名——引擎是文档事实源，meta 只是展示覆盖。
    """
    rag = await registry.get(workspace)
    page = await rag.doc_status.get_docs_by_statuses_page(
        list(DocStatus), limit=_LIST_PAGE_LIMIT
    )
    rows = [
        {
            "id": _doc_field(rec, "id"),
            "status": _status_value(_doc_field(rec, "status", "pending")),
            "file_path": _doc_field(rec, "file_path"),
            "created_at": _doc_field(rec, "created_at"),
            "updated_at": _doc_field(rec, "updated_at"),
        }
        for rec in page.docs.values()
    ]
    rows.sort(key=lambda r: r["created_at"], reverse=True)
    meta_map = await doc_meta_repo.get_map(
        pool, kb_id=kb_id, doc_ids=[r["id"] for r in rows if r["id"]]
    )
    for r in rows:
        m = meta_map.get(r["id"]) if r["id"] else None
        r["display_name"] = m["display_name"] if m else None
        r["description"] = m["description"] if m else None
    return rows


async def patch_document_meta(
    registry: RagRegistry,
    pool: asyncpg.Pool,
    *,
    workspace: str,
    kb_id: str,
    tenant_id: str,
    user_id: str,
    doc_id: str,
    patch: dict[str, object],
) -> dict | None:
    """更新文档显示名/描述（业务层元数据，不动引擎）。

    patch 只含调用方显式提供的字段（router 按 model_fields_set 组装）；
    值为 None 或空白串 = 清除该字段。doc 不存在返回 None（404）。
    """
    rag = await registry.get(workspace)
    docs = await rag.aget_docs_by_ids([doc_id])
    if doc_id not in docs:
        return None

    if "display_name" in patch:
        v = patch["display_name"]
        if v is not None and len(str(v).strip()) > 200:
            raise BadRequestError("显示名称不能超过 200 字符")
    if "description" in patch:
        v = patch["description"]
        if v is not None and len(str(v).strip()) > 500:
            raise BadRequestError("描述不能超过 500 字符")

    existing = await doc_meta_repo.get(pool, kb_id=kb_id, doc_id=doc_id)
    new_name = existing["display_name"] if existing else None
    new_desc = existing["description"] if existing else None
    if "display_name" in patch:
        v = patch["display_name"]
        new_name = str(v).strip() if v is not None and str(v).strip() else None
    if "description" in patch:
        v = patch["description"]
        new_desc = str(v).strip() if v is not None and str(v).strip() else None

    row = await doc_meta_repo.upsert(
        pool,
        kb_id=kb_id,
        doc_id=doc_id,
        tenant_id=tenant_id,
        user_id=user_id,
        display_name=new_name,
        description=new_desc,
    )
    return {
        "id": doc_id,
        "display_name": row["display_name"],
        "description": row["description"],
        "updated_at": row["updated_at"].isoformat(),
    }


async def get_document_status(
    registry: RagRegistry, *, workspace: str, doc_id: str
) -> dict | None:
    """查单个文档的处理状态（含分块数/错误信息等全量字段）。"""
    rag = await registry.get(workspace)
    docs = await rag.aget_docs_by_ids([doc_id])
    if doc_id not in docs:
        return None
    st = docs[doc_id]
    return {
        "id": doc_id,
        "status": _status_value(_doc_field(st, "status", "pending")),
        "file_path": _doc_field(st, "file_path"),
        "content_length": _doc_field(st, "content_length"),
        "content_summary": _doc_field(st, "content_summary"),
        "chunks_count": _doc_field(st, "chunks_count"),
        "error_msg": _doc_field(st, "error_msg"),
        "created_at": _doc_field(st, "created_at"),
        "updated_at": _doc_field(st, "updated_at"),
    }
