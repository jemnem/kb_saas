"""统一模型入口——全项目唯一真正发起模型调用的地方。

规则：
- LightRAG 的 llm_model_func / embedding_func 只允许注入本模块的
  unified_llm / unified_embedding，不给任何用途单配函数。一旦哪个用途
  绕开这里，埋点、并发闸门、超时、重试全部失效。
- 埋点一次不漏：每次调用记录 traceId、耗时、token 用量、供应商缓存命中。
- 并发闸门用信号量：超限请求排队而不是压垮上游；闸门等待不计入调用超时。
- 超时与重试只针对瞬时故障（网络/限流/上游 5xx）；鉴权、参数类错误
  立即失败，重试只会重复同样的错。
- 上游细节不外泄：最终失败统一抛 ModelCallError（502），原始错误只进日志。

token 计数说明：LightRAG 自带的 LLM 缓存在调用本函数之前就已生效
（enable_llm_cache），缓存命中根本到不了这里；可观测的只有供应商侧缓存
（usage.prompt_tokens_details.cached_tokens），照实记录。
"""

from __future__ import annotations

import asyncio
import time
import uuid
from collections.abc import AsyncIterator
from typing import Any

from openai import APIConnectionError, APITimeoutError, AsyncOpenAI, InternalServerError, RateLimitError

from app.config import settings
from app.errors import ModelCallError
from app.logging import get_logger

logger = get_logger(__name__)

# 进程级并发闸门：所有模型调用共享一个信号量（跨实例、跨 workspace）
_gate = asyncio.Semaphore(settings.llm_max_concurrency)

_client: AsyncOpenAI | None = None
_embedding_client: AsyncOpenAI | None = None

# 供验证脚本/埋点消费的进程级计数器
stats: dict[str, int] = {"calls": 0, "llm_tokens_in": 0, "llm_tokens_out": 0, "embedding_calls": 0}

# 向量单条输入安全长度（供应商 400 阈值实测在 12k~15k 字符，取保守值）
_MAX_EMBED_CHARS = 8000

# 允许透传给供应商的生成参数；其余 kwargs（如 LightRAG 的
# keyword_extraction）属于调用方语义，不发给 API
_PROVIDER_KEYS = frozenset({"temperature", "max_tokens", "top_p"})


def _thinking_kwargs() -> dict[str, Any]:
    """火山 Ark doubao-seed 系列深度思考开关（LLM_THINKING=enabled/disabled）。

    思考输出占 completion token 大头，是查询首 token 延迟的元凶（实测关掉后
    keyword 抽取从 3000+ token 降到 ~几十）。经 extra_body 透传给 Ark API。
    """
    enabled = settings.llm_thinking.strip().lower() == "enabled"
    return {"extra_body": {"thinking": {"type": "enabled" if enabled else "disabled"}}}

# 值得重试的瞬时故障
_TRANSIENT_ERRORS = (asyncio.TimeoutError, APITimeoutError, APIConnectionError, RateLimitError, InternalServerError)


def get_client() -> AsyncOpenAI:
    """惰性创建供应商客户端（单例）。测试可临时替换。"""
    global _client
    if _client is None:
        _client = AsyncOpenAI(
            base_url=settings.openai_api_base,
            api_key=settings.openai_api_key,
            # SDK 自带的重试归零：重试策略只归本模块管，
            # 两层重试叠加会把最坏等待时间乘起来
            max_retries=0,
        )
    return _client


def get_embedding_client() -> AsyncOpenAI:
    """向量专用客户端：向量可走独立供应商（host/key 与主 LLM 不同）。"""
    global _embedding_client
    if _embedding_client is None:
        _embedding_client = AsyncOpenAI(
            base_url=settings.embedding_api_base,
            api_key=settings.embedding_api_key,
            max_retries=0,  # 重试策略归统一入口管，SDK 自带重试必须归零
        )
    return _embedding_client


def _new_trace_id() -> str:
    # traceId 与 requestId 解耦：一个请求（requestId）可能触发多次模型调用，
    # 每次调用有自己的 traceId，日志里两者同现即可双向关联
    return uuid.uuid4().hex[:12]


def _is_transient(exc: Exception) -> bool:
    return isinstance(exc, _TRANSIENT_ERRORS)


async def unified_llm(
    prompt: str,
    *,
    system_prompt: str | None = None,
    history_messages: list[dict[str, Any]] | None = None,
    timeout_seconds: int | None = None,
    **kwargs: Any,
) -> str | AsyncIterator[str]:
    """统一的 LLM 文本生成入口。调用方传 stream=True 时返回 async generator，
    否则返回助手回复文本。"""
    trace_id = _new_trace_id()
    messages: list[dict[str, Any]] = []
    if system_prompt:
        messages.append({"role": "system", "content": system_prompt})
    if history_messages:
        messages.extend(history_messages)
    messages.append({"role": "user", "content": prompt})

    # 引擎流式查询会传 stream=True：真流式要求 LLM 函数返回 async generator
    # （引擎按返回类型判定：str=非流式，AsyncIterator=流式）。非流式调用忽略该键。
    if kwargs.get("stream"):
        kwargs.pop("stream")
        return unified_llm_stream(
            prompt, system_prompt=system_prompt, history_messages=history_messages, **kwargs
        )

    provider_kwargs = {k: v for k, v in kwargs.items() if k in _PROVIDER_KEYS}
    provider_kwargs.update(_thinking_kwargs())
    timeout = timeout_seconds if timeout_seconds is not None else settings.llm_timeout_seconds

    async with _gate:
        started = time.monotonic()
        for attempt in range(1, settings.llm_retry_attempts + 2):  # 1 次原始 + N 次重试
            try:
                resp = await asyncio.wait_for(
                    get_client().chat.completions.create(
                        model=settings.llm_model,
                        messages=messages,
                        **provider_kwargs,
                    ),
                    timeout=timeout,
                )
                break
            except Exception as exc:
                elapsed_ms = int((time.monotonic() - started) * 1000)
                if not _is_transient(exc) or attempt > settings.llm_retry_attempts:
                    logger.error(
                        "模型调用最终失败",
                        extra={
                            "traceId": trace_id,
                            "elapsed_ms": elapsed_ms,
                            "attempt": attempt,
                            "error_type": type(exc).__name__,
                            "error_brief": str(exc)[:200],
                        },
                    )
                    raise ModelCallError(
                        "模型调用失败，请稍后重试",
                        details={"traceId": trace_id},
                    ) from exc
                backoff = settings.llm_retry_backoff_seconds * (2 ** (attempt - 1))
                logger.warning(
                    "模型调用瞬时失败，准备重试",
                    extra={
                        "traceId": trace_id,
                        "attempt": attempt,
                        "backoff_seconds": backoff,
                        "error_type": type(exc).__name__,
                    },
                )
                await asyncio.sleep(backoff)

    elapsed_ms = int((time.monotonic() - started) * 1000)
    usage = getattr(resp, "usage", None)
    cached_tokens = getattr(getattr(usage, "prompt_tokens_details", None), "cached_tokens", 0) or 0
    answer = resp.choices[0].message.content or ""

    stats["calls"] += 1
    stats["llm_tokens_in"] += usage.prompt_tokens if usage else 0
    stats["llm_tokens_out"] += usage.completion_tokens if usage else 0

    # 文档要求的核心埋点：traceId / 耗时 / token，一条全齐
    logger.info(
        "模型调用完成",
        extra={
            "traceId": trace_id,
            "model": settings.llm_model,
            "elapsed_ms": elapsed_ms,
            "prompt_tokens": usage.prompt_tokens if usage else None,
            "completion_tokens": usage.completion_tokens if usage else None,
            "cached_tokens": cached_tokens,  # 供应商侧缓存命中
            "prompt_chars": len(prompt),  # 只记长度，原文不落盘
        },
    )
    return answer


async def unified_llm_stream(
    prompt: str,
    system_prompt: str | None = None,
    history_messages: list[dict[str, Any]] | None = None,
    **kwargs: Any,
):
    """流式生成入口：与 unified_llm 同一协议，逐 token 产出。

    重试只覆盖"首包之前"的失败（连接/鉴权/参数错误在建立流时即抛出）；
    一旦开始产出就无法安全重试（会产生重复片段），后续异常直接上抛。
    流式响应的 usage 由各供应商在末包提供，此处不统计 token。
    """
    trace_id = _new_trace_id()
    history_messages = history_messages or []
    messages: list[dict[str, Any]] = []
    if system_prompt:
        messages.append({"role": "system", "content": system_prompt})
    messages.extend(history_messages)
    messages.append({"role": "user", "content": prompt})

    provider_kwargs = {k: v for k, v in kwargs.items() if k in _PROVIDER_KEYS}
    provider_kwargs.update(_thinking_kwargs())
    timeout = settings.llm_timeout_seconds

    async with _gate:
        started = time.monotonic()
        try:
            stream = await asyncio.wait_for(
                get_client().chat.completions.create(
                    model=settings.llm_model,
                    messages=messages,
                    stream=True,
                    **provider_kwargs,
                ),
                timeout=timeout,
            )
            async for chunk in stream:
                if not chunk.choices:
                    continue
                delta = chunk.choices[0].delta.content
                if delta:
                    yield delta
        except Exception as exc:
            logger.error(
                "流式模型调用失败",
                extra={
                    "traceId": trace_id,
                    "elapsed_ms": int((time.monotonic() - started) * 1000),
                    "error_type": type(exc).__name__,
                    "error_brief": str(exc)[:200],
                },
            )
            raise ModelCallError(
                "模型调用失败，请稍后重试", details={"traceId": trace_id}
            ) from exc
        logger.info(
            "流式模型调用完成",
            extra={
                "traceId": trace_id,
                "model": settings.llm_model,
                "elapsed_ms": int((time.monotonic() - started) * 1000),
                "prompt_chars": len(prompt),
            },
        )


async def unified_embedding(texts: list[str], *, timeout_seconds: int | None = None) -> list[list[float]]:
    """统一的向量生成入口，与 unified_llm 共享闸门/超时/重试。"""
    # bge-m3 单条输入超上限（实测 ~12k 字符起供应商返回 400 code 20015）会让
    # 整批失败；LightRAG 合并同名关系时拼接描述可能产生超长文本。检索向量
    # 对截尾不敏感，统一截断到安全长度，避免一条坏数据炸掉整批 2941 条。
    texts = [t[:_MAX_EMBED_CHARS] for t in texts]
    trace_id = _new_trace_id()
    timeout = timeout_seconds if timeout_seconds is not None else settings.llm_timeout_seconds

    async with _gate:
        started = time.monotonic()
        for attempt in range(1, settings.llm_retry_attempts + 2):
            try:
                resp = await asyncio.wait_for(
                    get_embedding_client().embeddings.create(model=settings.embedding_model, input=texts),
                    timeout=timeout,
                )
                break
            except Exception as exc:
                elapsed_ms = int((time.monotonic() - started) * 1000)
                if not _is_transient(exc) or attempt > settings.llm_retry_attempts:
                    logger.error(
                        "向量调用最终失败",
                        extra={"traceId": trace_id, "elapsed_ms": elapsed_ms, "error_type": type(exc).__name__},
                    )
                    raise ModelCallError("向量调用失败", details={"traceId": trace_id}) from exc
                await asyncio.sleep(settings.llm_retry_backoff_seconds * (2 ** (attempt - 1)))

    elapsed_ms = int((time.monotonic() - started) * 1000)
    stats["embedding_calls"] += 1
    logger.info(
        "向量调用完成",
        extra={
            "traceId": trace_id,
            "model": settings.embedding_model,
            "elapsed_ms": elapsed_ms,
            "batch_size": len(texts),
        },
    )
    return [item.embedding for item in resp.data]


__all__ = ["unified_llm", "unified_embedding", "get_client", "stats"]