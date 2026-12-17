"""实例注册表——按 workspace 管理 LightRAG 实例的查/建/复用/释放。

规则：
- 实例是"运行句柄不是数据"：workspace 对应哪些文档在 PG 里，实例只是持有
  连接与缓存的内存对象，淘汰实例不丢数据，重建实例即可恢复服务。
- 引擎没有自动回收：空闲淘汰必须先 finalize_storages() 释放连接；
  正在入库（busy）的实例绝不允许被淘汰。
- 同一 workspace 并发 get 只允许创建一次：per-workspace 锁串行化
  "检查-创建-登记"，避免双实例写同一存储命名空间。
- 模型调用只注入一个函数（llm_func），不给用途单配——埋点收敛是任务 ⑤ 的生命线。
- MVP7.5 例外：角色通道经引擎原生 role_llm_configs 注入 unified_llm_for_role
  包装（按 role 分流 per-channel client），其内部仍收敛 llm_client 统一核心，
  不是旁路；未配置通道不进字典，引擎回落 base llm_func（行为与现状一致）。

环境桥接：
- LightRAG 的 PG 存储读 POSTGRES_HOST/PORT/USER/PASSWORD/DATABASE（注意不是
  compose 的 POSTGRES_DB），本模块把 DATABASE_URL 解析后写入，业务代码无感。
- POSTGRES_WORKSPACE 一旦存在会把所有实例重映射到同一空间（串库事故），
  config.py 已禁止，这里再挡一次（纵深防御）。
"""

from __future__ import annotations

import asyncio
import os
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from collections.abc import AsyncGenerator
from typing import Any, Awaitable, Callable
from urllib.parse import urlsplit

import numpy as np
from lightrag import LightRAG
from lightrag.llm_roles import RoleLLMConfig
from lightrag.utils import EmbeddingFunc, validate_workspace

from app.config import BASE_DIR, settings
from app.llm_client import unified_llm_for_role
from app.logging import get_logger

logger = get_logger(__name__)

DEFAULT_MAX_IDLE_SECONDS = 1800  # 空闲 30 分钟淘汰（实例冷启动 ~400ms，过短会让用户切页回来撞冷启动）
DEFAULT_REAP_INTERVAL_SECONDS = 30

# MVP7：kb.language → 引擎 addon_params.language 映射（抽取输出语言指令）。
# 语言是实例级静态配置：仅在实例首次创建时经 language_lookup 注入，
# 实例缓存后固化——天然满足「KB 内语言全生命周期统一」。
_ENGINE_LANGUAGE = {"zh": "简体中文", "en": "English"}


async def _embed_as_2d_array(
    texts: list[str], *, embedding_func: Callable[[list[str]], Awaitable[list[list[float]]]]
) -> np.ndarray:
    """EmbeddingFunc 契约要求 2D numpy 数组 (向量数, 维度)，
    llm_client 返回 list[list[float]]，在此统一转换。

    必须是模块级函数经 partial 注入依赖：引擎初始化会 deepcopy 配置，
    绑定方法会把持有 asyncio.Task 的注册表一起拖进 deepcopy（不可 pickle）。
    """
    return np.asarray(await embedding_func(texts), dtype=np.float32)


def _build_role_llm_configs() -> dict[str, RoleLLMConfig] | None:
    """按已配置通道组装引擎角色覆盖（MVP7.5 Stage 2，规划 3.4）。

    只覆盖 settings.llm_channels 中出现的角色，未配置角色不进字典——引擎侧
    `raw_func = cfg.func or base_llm_func` 回落 base llm_func（主配置），
    零配置返回 None 与现状完全一致。RoleLLMConfig 的 max_async/timeout 传
    None 是引擎原生语义：回落 llm_model_max_async / default_llm_timeout
    （llm_roles.py RoleLLMConfig docstring），不报错。

    func 必须引用模块级函数：引擎初始化 asdict 会 deepcopy partial（绑定
    方法会把持有 asyncio.Task 的注册表拖进去——见 _embed_as_2d_array 注释）；
    模块级函数被原子拷贝，拷出的 partial 行为不变。引擎对角色 func 的调用
    约定是 prompt 位置传参 + hashing_kv 等 kwargs（_wrap_llm_role_func 绑定），
    unified_llm_for_role(prompt, *, role, **kwargs) 完整承接。
    """
    configs = {
        channel.role: RoleLLMConfig(
            func=partial(unified_llm_for_role, role=channel.role),
            max_async=channel.max_async,
            timeout=channel.timeout,
        )
        for channel in settings.llm_channels
    }
    return configs or None


def _apply_pg_env() -> None:
    """把 settings.database_url 桥接成 LightRAG PG 存储认的环境变量。幂等。"""
    if os.environ.get("POSTGRES_WORKSPACE"):
        raise RuntimeError(
            "检测到 POSTGRES_WORKSPACE 环境变量：它会把所有租户重映射到同一存储空间，"
            "导致串库。workspace 只能由注册表按 kb 元数据传入。"
        )
    parts = urlsplit(settings.database_url)
    bridge = {
        "POSTGRES_HOST": parts.hostname or "localhost",
        "POSTGRES_PORT": str(parts.port or 5432),
        "POSTGRES_USER": parts.username or "postgres",
        "POSTGRES_PASSWORD": parts.password or "",
        "POSTGRES_DATABASE": parts.path.lstrip("/"),
    }
    for key, value in bridge.items():
        if value is not None:
            os.environ.setdefault(key, value)


@dataclass
class _Entry:
    """一个 workspace 的运行句柄 + 生命周期状态。"""

    rag: LightRAG
    busy: int = 0  # >0 表示有入库等长操作进行中，禁止空闲淘汰
    last_used: float = field(default_factory=time.monotonic)


class RagRegistry:
    """LightRAG 实例的容器。创建时机由启动处决定（Stage 3 lifespan）。"""

    def __init__(
        self,
        llm_func: Callable[..., Awaitable[str]],
        embedding_func: Callable[[list[str]], Awaitable[list[list[float]]]],
        *,
        working_dir: Path | None = None,
        max_idle_seconds: int = DEFAULT_MAX_IDLE_SECONDS,
        reap_interval_seconds: int = DEFAULT_REAP_INTERVAL_SECONDS,
        language_lookup: Callable[[str], Awaitable[str | None]] | None = None,
    ) -> None:
        _apply_pg_env()
        self._llm_func = llm_func
        self._embedding_func = embedding_func
        # MVP7：workspace → kb.language 解析器（仅建实例时调用一次）
        self._language_lookup = language_lookup
        # working_dir 显式指定：默认 ./rag_storage 随启动目录漂移；
        # PG 模式下它仍承载文件锁，路径不稳定 = 锁失效
        self._working_dir = str(working_dir or BASE_DIR / "data" / "rag_storage")
        self._max_idle_seconds = max_idle_seconds
        self._reap_interval_seconds = reap_interval_seconds
        self._entries: dict[str, _Entry] = {}
        # per-workspace 创建锁：条目一旦创建永不删除。
        # 若 release 时顺手删锁，等待该锁的并发 get 会拿到新锁对象，
        # 与持旧锁的创建路径互不排斥，同一 workspace 可能创建出两个实例。
        self._locks: dict[str, asyncio.Lock] = {}
        self._state_lock = asyncio.Lock()  # 只保护 _locks 字典本身
        self._reaper: asyncio.Task[None] | None = None

    # ---------- 查 / 建 / 复用 ----------

    async def get(self, workspace: str) -> LightRAG:
        """命中即续期返回；未命中懒创建（并发下只创建一次）。"""
        validate_workspace(workspace)  # 复用引擎校验：防路径穿越，'$' 开头保留名
        lock = await self._workspace_lock(workspace)
        async with lock:
            entry = self._entries.get(workspace)
            if entry is not None:
                entry.last_used = time.monotonic()
                return entry.rag

            # MVP7 语言接线：按 workspace 查 kb.language 映射为引擎 addon_params；
            # 查不到（行已删/未知代码）则不传，引擎回落默认英文。
            addon_params: dict[str, str] | None = None
            if self._language_lookup is not None:
                language = await self._language_lookup(workspace)
                engine_language = _ENGINE_LANGUAGE.get(language or "")
                if engine_language is not None:
                    addon_params = {"language": engine_language}

            rag = LightRAG(
                workspace=workspace,
                working_dir=self._working_dir,
                kv_storage="PGKVStorage",
                vector_storage="PGVectorStorage",
                graph_storage="PGTableGraphStorage",  # PGGraphStorage 依赖未装的 AGE 扩展
                doc_status_storage="PGDocStatusStorage",
                llm_model_func=self._llm_func,
                llm_model_name=settings.llm_model,
                # MVP7.5：已配置角色走 per-channel 包装，未配置角色引擎回落 base
                role_llm_configs=_build_role_llm_configs(),
                addon_params=addon_params,
                embedding_func=EmbeddingFunc(
                    embedding_dim=settings.embedding_dim,
                    func=partial(_embed_as_2d_array, embedding_func=self._embedding_func),
                    # 向量表按模型名加后缀隔离：换嵌入模型时新旧向量不混表
                    model_name=settings.embedding_model,
                ),
            )
            await rag.initialize_storages()
            self._entries[workspace] = _Entry(rag=rag)
            logger.info("创建 LightRAG 实例", extra={"workspace": workspace})
            return rag

    @asynccontextmanager
    async def busy(self, workspace: str) -> AsyncGenerator[None]:
        """标记长操作进行中：空闲淘汰跳过该实例，不影响正常读写。"""
        entry = self._entries.get(workspace)
        if entry is None:
            raise RuntimeError(f"workspace {workspace!r} 的实例不存在（先 get 再 busy）")
        entry.busy += 1
        try:
            yield
        finally:
            entry.busy -= 1

    # ---------- 释放 ----------

    async def release(self, workspace: str, *, force: bool = True) -> bool:
        """显式释放：finalize_storages() 后移除登记。

        force=False 供空闲淘汰使用：busy 中则跳过。
        """
        lock = await self._workspace_lock(workspace)
        async with lock:
            entry = self._entries.pop(workspace, None)
            if entry is None:
                return False
            if entry.busy > 0 and not force:
                # 空闲淘汰撞上入库进行中：放回登记，跳过本次
                self._entries[workspace] = entry
                return False
            await entry.rag.finalize_storages()
            logger.info(
                "释放 LightRAG 实例",
                extra={"workspace": workspace, "forced": force},
            )
            return True

    async def close_all(self) -> None:
        """进程退出（Stage 3 lifespan 关闭段）释放全部实例。"""
        await self.stop_reaper()
        workspaces = list(self._entries)
        for ws in workspaces:
            await self.release(ws, force=True)
        logger.info("注册表已清空", extra={"count": len(workspaces)})

    # ---------- 空闲淘汰 ----------

    def start_reaper(self) -> None:
        """启动后台淘汰任务。幂等。"""
        if self._reaper is None or self._reaper.done():
            self._reaper = asyncio.create_task(self._reap_loop())

    async def stop_reaper(self) -> None:
        if self._reaper is None:
            return
        self._reaper.cancel()
        try:
            await self._reaper
        except asyncio.CancelledError:
            pass
        self._reaper = None

    async def _reap_loop(self) -> None:
        while True:
            await asyncio.sleep(self._reap_interval_seconds)
            try:
                await self._reap_once()
            except Exception:
                logger.exception("空闲淘汰任务异常", extra={"continue": True})

    async def _reap_once(self) -> None:
        now = time.monotonic()
        candidates = [
            ws
            for ws, entry in self._entries.items()
            if entry.busy == 0 and now - entry.last_used > self._max_idle_seconds
        ]
        for ws in candidates:
            # release 内部再加锁复查：快照后若恰好开始入库（busy>0）则跳过
            await self.release(ws, force=False)

    # ---------- 内部 ----------

    async def _workspace_lock(self, workspace: str) -> asyncio.Lock:
        async with self._state_lock:
            return self._locks.setdefault(workspace, asyncio.Lock())
