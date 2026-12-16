"""知识库业务规则：建库编排 / 列表 / 删库清理。

规则：
- workspace 由服务层生成（uuid4 十六进制，全局唯一），绝不从请求接收——
  它决定引擎存储命名空间，调用方可伪造的字段一概不信（Stage 4 铁律的延续）。
- 删库 = 先清引擎数据再删业务行：引擎清理失败时业务行还在，用户可重试；
  反过来先删行会留下"孤儿 workspace"，没人再有能力清理它。
- 引擎清理走 busy 上下文：标记长操作进行中，空闲淘汰不会中途回收实例；
  清完 release 显式释放（finalize_storages 后移出登记表）。
"""

from __future__ import annotations

import uuid

import asyncpg

from app.errors import BadRequestError, ConflictError
from app.logging import get_logger
from app.rag_registry import RagRegistry
from app.repos import kb_repo

logger = get_logger(__name__)

_NAME_MAX_LEN = 100


async def create_kb(
    pool: asyncpg.Pool, *, tenant_id: str, name: str, language: str
) -> asyncpg.Record:
    """建库：校验名称 → 生成 workspace → 落业务表。

    language（'zh'/'en'）为 KB 级抽取语言（MVP7），路由层 Literal 已校验，
    这里直传；建后不可改，改语言 = 重建 KB。
    同租户重名撞 (tenant_id, name) 唯一约束，转成 409 业务语义。
    """
    cleaned = name.strip()
    if not cleaned:
        raise BadRequestError("知识库名称不能为空")
    if len(cleaned) > _NAME_MAX_LEN:
        raise BadRequestError(f"知识库名称不能超过 {_NAME_MAX_LEN} 个字符")

    try:
        kb = await kb_repo.create_kb(
            pool, tenant_id=tenant_id, name=cleaned, language=language,
            workspace=uuid.uuid4().hex,
        )
    except asyncpg.UniqueViolationError as exc:
        raise ConflictError(f"知识库名称「{cleaned}」已存在") from exc

    logger.info(
        "知识库已创建",
        extra={"kb_id": str(kb["id"]), "tenant_id": tenant_id},
    )
    return kb


async def list_kbs(pool: asyncpg.Pool, *, tenant_id: str) -> list[asyncpg.Record]:
    return await kb_repo.list_by_tenant(pool, tenant_id)


async def delete_kb(
    registry: RagRegistry, pool: asyncpg.Pool, *, workspace: str, kb_id: str
) -> None:
    """删库编排：清空该 workspace 的引擎存储 → 删业务行 → 释放实例。

    顺序不可倒：业务行删了但引擎没清，workspace 成孤儿，重试也无从下手。
    """
    rag = await registry.get(workspace)
    async with registry.busy(workspace):
        # _business_storages() 枚举除配置外的全部 12 个存储（lightrag-hku==1.5.8 锁定）；
        # 整库丢弃无需逐文档走 adelete_by_doc_id（共享实体护栏只在文档级删除有意义）
        for storage_name, storage in rag._business_storages():
            if storage is not None:
                await storage.drop()
    await registry.release(workspace, force=True)
    await kb_repo.delete_kb(pool, kb_id)

    logger.info("知识库已删除", extra={"kb_id": kb_id})
