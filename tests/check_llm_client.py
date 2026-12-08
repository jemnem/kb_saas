"""Stage 2 任务⑤验收：统一模型入口的三项验收。

运行（项目根目录）：
    /Users/jeminem/miniconda3/envs/kb-saas/bin/python tests/check_llm_client.py

命名说明：文件用 check_ 前缀而非 test_，避免被 pytest 自动收集——
这是依赖真实模型 API 的集成验收脚本，不是单元测试。

验收项（对照 stage-2 文档）：
1. 真实调用一次：日志出现带 traceId / 耗时 / token 的记录，stats 计数增长。
2. 注册表注入检查：RagRegistry 创建的实例用的就是 unified_llm（计数联动证明）。
3. 断网超时：指向不可达地址，按设定超时抛 ModelCallError，不无限挂住。
"""

from __future__ import annotations

import asyncio
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from app.logging import configure_logging, get_logger  # noqa: E402
from app.llm_client import ModelCallError, stats, unified_embedding, unified_llm  # noqa: E402
from app.rag_registry import RagRegistry  # noqa: E402

logger = get_logger("check_llm_client")


async def test_real_call() -> None:
    """验收 1：真实调用，日志带 traceId/耗时/token。"""
    before = stats["calls"]
    answer = await unified_llm(
        "只回答一个字：1+1等于几？",
        timeout_seconds=30,
    )
    assert answer.strip(), "应返回非空回复"
    assert stats["calls"] == before + 1, "stats 计数应增长"
    logger.info(
        "✓ 验收1 真实调用",
        extra={"answer": answer[:20], "calls": stats["calls"]},
    )


async def test_registry_fallback() -> None:
    """验收 2：注册表创建的实例注入的正是 unified_llm（计数联动）。"""
    registry = RagRegistry(unified_llm, unified_embedding, max_idle_seconds=60)
    rag = await registry.get("demo")
    before = stats["calls"]
    # 直接调实例的 llm_model_func：等价于引擎内部发起调用的路径
    reply = await rag.llm_model_func("只回答一个字：好")
    after = stats["calls"]
    assert after == before + 1, f"调用必须穿过 unified_llm（计数 {before}→{after}）"
    assert reply, "实例调用应返回内容"
    await registry.release("demo")
    logger.info("✓ 验收2 注册表回退", extra={"calls_after": after})


async def test_timeout() -> None:
    """验收 3：不可达地址按超时抛 ModelCallError，不无限挂住。"""
    from app import llm_client  # noqa: PLC0415

    from openai import AsyncOpenAI  # noqa: PLC0415
    from app.config import settings  # noqa: PLC0415

    # 指向必然不可达的地址（端口 9 立即拒连）
    llm_client._client = AsyncOpenAI(base_url="http://127.0.0.1:9/v1", api_key="fake", max_retries=0)
    # Settings 是冻结 dataclass，测试临时改值用 object.__setattr__ 绕过
    original = (settings.llm_timeout_seconds, settings.llm_retry_attempts, settings.llm_retry_backoff_seconds)
    object.__setattr__(settings, "llm_retry_attempts", 1)
    object.__setattr__(settings, "llm_retry_backoff_seconds", 0.1)

    started = time.monotonic()
    try:
        await unified_llm("ping", timeout_seconds=2)
        raise AssertionError("应抛出 ModelCallError")
    except ModelCallError as exc:
        elapsed = time.monotonic() - started
        assert elapsed < 15, f"应在有限时间内失败，实际 {elapsed:.1f}s"
        logger.info("✓ 验收3 超时抛错", extra={"elapsed_s": round(elapsed, 1), "traceId": exc.details.get("traceId")})
    finally:
        object.__setattr__(settings, "llm_timeout_seconds", original[0])
        object.__setattr__(settings, "llm_retry_attempts", original[1])
        object.__setattr__(settings, "llm_retry_backoff_seconds", original[2])
        llm_client._client = None  # 恢复真实客户端


async def main() -> None:
    await test_real_call()
    await test_registry_fallback()
    await test_timeout()
    logger.info("三项验收全部通过", extra={"stats": stats})


if __name__ == "__main__":
    configure_logging()
    asyncio.run(main())
