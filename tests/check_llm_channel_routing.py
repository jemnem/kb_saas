"""MVP7.5 Stage 2 验收：轻量分流验证（不依赖 DB，真实 API 调用）。

运行（项目根目录）：
    /Users/jeminem/miniconda3/envs/kb-saas/bin/python tests/check_llm_channel_routing.py

命名说明：check_ 前缀避免被 pytest 收集——依赖真实模型 API 的验收脚本
（tests/check_llm_client.py 同款惯例）。

取舍说明：当前 .env 只有主 LLM 一家 provider（火山 Ark），没有第二 provider
可指。按 Stage 2 指令采用降级方案——通道复用主配置的 host/key/模型名（真实
调用必然可达），分流证明力来自：
1. per-channel client 路径：_channel_clients 出现通道键，且与主 client 单例
   是不同 AsyncOpenAI 实例（流量确实走通道客户端，不是主路径）；
2. 统一入口日志：role 标签（extract/query）+ model 字段指向通道 model；
3. 未配置角色（keyword）不构造通道客户端——回落路径不受影响。
换第二 provider 时只改通道构造参数（model/api_base/api_key），断言不变。

验收对照：验收 3/4 的可离线部分（通道分流 + role 标签 + 流式）；入库级
smoke（真实抽取流量与回落）依赖 PG 隧道与真实文档，见 Stage 3。
"""

from __future__ import annotations

import asyncio
import logging
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from app.config import LLMChannelConfig, settings  # noqa: E402
from app.logging import configure_logging, get_logger  # noqa: E402

logger = get_logger("check_llm_channel_routing")


class _RecordCapture(logging.Handler):
    """捕获统一入口日志的 extra 字段（role/model 落在 record.__dict__）。"""

    def __init__(self) -> None:
        super().__init__(level=logging.INFO)
        self.records: list[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)

    def by_role(self, role: str) -> list[logging.LogRecord]:
        return [r for r in self.records if getattr(r, "role", None) == role]


async def main() -> None:
    from app import llm_client  # noqa: PLC0415

    # 通道复用主配置 host/key/模型名（第二 provider 缺席的降级取舍，见模块注释）
    def _channel(role: str) -> LLMChannelConfig:
        return LLMChannelConfig(
            role=role,
            binding=settings.llm_binding,
            model=settings.llm_model,
            api_base=settings.openai_api_base,
            api_key=settings.openai_api_key,
            timeout=None,
            max_async=None,
        )

    capture = _RecordCapture()
    llm_client_logger = logging.getLogger("app.llm_client")
    llm_client_logger.addHandler(capture)

    original_channels = settings.llm_channels
    object.__setattr__(settings, "llm_channels", (_channel("extract"), _channel("query")))
    try:
        # ---- 未配置角色走主配置（回落路径不受影响，验收 5 前置） ----
        main_client = llm_client.get_client()
        answer = await llm_client.unified_llm_for_role("只回答一个字：2+2等于几？", role="keyword")
        assert answer.strip(), "未配置角色应正常返回"
        assert all(k[0] != "keyword" for k in llm_client._channel_clients), (
            "keyword 未配置通道，不应构造通道客户端"
        )

        # ---- 验收 3（可离线部分）：extract 通道分流 ----
        extract = await llm_client.unified_llm_for_role("只回答一个字：1+1等于几？", role="extract")
        assert extract.strip(), "extract 通道应正常返回"
        ch_key = ("extract", settings.openai_api_base, settings.openai_api_key, settings.llm_model)
        assert ch_key in llm_client._channel_clients, "extract 调用应走 per-channel 客户端"
        assert llm_client._channel_clients[ch_key] is not main_client, (
            "通道客户端与主客户端必须是不同实例（分流证据）"
        )
        done = [r for r in capture.by_role("extract") if r.getMessage() == "模型调用完成"]
        assert done and getattr(done[-1], "model", None) == settings.llm_model, (
            "extract 完成日志应带 role=extract 与通道 model"
        )
        trace_id = getattr(done[-1], "traceId", None)

        # ---- 验收 4（可离线部分）：query 通道流式 ----
        chunks = [
            c
            async for c in await llm_client.unified_llm_for_role(
                "只说两个字：收到", role="query", stream=True
            )
        ]
        streamed = "".join(chunks)
        assert streamed.strip(), "query 通道流式应有产出"
        q_key = ("query", settings.openai_api_base, settings.openai_api_key, settings.llm_model)
        assert q_key in llm_client._channel_clients, "query 流式调用应走 per-channel 客户端"
        q_done = [r for r in capture.by_role("query") if r.getMessage() == "流式模型调用完成"]
        assert q_done, "query 流式完成日志应带 role=query"
    finally:
        object.__setattr__(settings, "llm_channels", original_channels)
        llm_client_logger.removeHandler(capture)
        llm_client._channel_clients.clear()

    logger.info(
        "✓ 分流验证全过（extract 通道分流 / keyword 回落主配置 / query 流式）",
        extra={"extract_traceId": trace_id, "streamed_chars": len(streamed)},
    )


if __name__ == "__main__":
    configure_logging()
    asyncio.run(main())
