"""Stage 2 验收：RagRegistry 的查/建/复用/释放/空闲淘汰行为。

运行（项目根目录）：
    /Users/jeminem/miniconda3/envs/kb-saas/bin/python tests/check_registry.py

命名说明：文件用 check_ 前缀而非 test_，避免被 pytest 自动收集——
这是依赖真实 PG 的集成验收脚本，不是单元测试。

模型函数用假实现（计数 + 固定向量），只验证注册表本身的生命周期逻辑，
不做真实模型调用——那是任务 ⑤ 验收的事。
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from app.logging import configure_logging, get_logger  # noqa: E402
from app.rag_registry import RagRegistry  # noqa: E402

logger = get_logger("check_registry")

llm_calls = {"count": 0}


async def fake_llm(prompt, *, system_prompt=None, history_messages=None, **kwargs):
    """假 LLM：只计数，证明注册表注入的是"这一个"函数。"""
    llm_calls["count"] += 1
    return f"fake-reply-{llm_calls['count']}"


async def fake_embedding(texts: list[str]) -> list[list[float]]:
    # 1536 维与 settings.embedding_dim 一致；全零向量不参与真实检索
    return [[0.0] * 1536 for _ in texts]


async def main() -> None:
    registry = RagRegistry(
        fake_llm,
        fake_embedding,
        max_idle_seconds=2,
        reap_interval_seconds=1,
    )

    # 1. 复用：连续两次 get 拿到同一个实例对象
    r1 = await registry.get("demo")
    r2 = await registry.get("demo")
    assert r1 is r2, "两次 get 应命中同一实例"
    logger.info("✓ 复用验证", extra={"same_object": r1 is r2})

    # 2. 不同 workspace 不同实例（隔离前提）
    other = await registry.get("ws-reading-club")
    assert other is not r1, "不同 workspace 必须是不同实例"
    await registry.release("ws-reading-club")

    # 3. busy 保护：空闲淘汰绝不杀正在入库的实例
    async with registry.busy("demo"):
        await asyncio.sleep(2.5)  # 超过 max_idle=2s，淘汰任务至少跑一轮
        still = (await registry.get("demo"))
        assert still is r1, "busy 中的实例不应被淘汰重建"
    logger.info("✓ busy 保护验证", extra={"survived_reap": still is r1})

    # 4. 释放后重建：拿到的是新对象
    await registry.release("demo")
    r3 = await registry.get("demo")
    assert r3 is not r1, "release 后再 get 必须是新实例"
    logger.info("✓ 释放重建验证", extra={"new_object": r3 is not r1})

    # 5. 空闲淘汰：不 busy、超时的实例被自动回收
    registry.start_reaper()
    await asyncio.sleep(4)  # idle>2s，等待淘汰任务执行
    remaining = list(registry._entries.keys())  # noqa: SLF001 验证脚本直接看内部状态
    logger.info("✓ 空闲淘汰验证", extra={"remaining": remaining})
    assert "demo" not in remaining, "空闲实例应被自动淘汰"

    await registry.close_all()
    logger.info("全部验证通过", extra={"llm_call_count": llm_calls["count"]})


if __name__ == "__main__":
    configure_logging()
    asyncio.run(main())
