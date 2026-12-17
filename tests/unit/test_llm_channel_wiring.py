"""MVP7.5 Stage 2 单测：rag_registry 组装引擎 role_llm_configs（角色接线）。

settings 单例替换沿用 Stage 1 模式（object.__setattr__ + fixture 恢复），
LightRAG 构造替换沿用 test_rag_registry 的 FakeRag 捕获模式——mock 引擎构造，
断言注入的 role_llm_configs 组装语义；注册表其余逻辑（锁、登记）是真的。

引擎语义基线（llm_roles.py RoleLLMConfig docstring / lightrag.py:2355）：
- 未配置角色不进字典 → 引擎 raw_func = cfg.func or base_llm_func 回落主配置；
- RoleLLMConfig 的 max_async/timeout 传 None → 回落引擎默认，不报错。
"""

from __future__ import annotations

from functools import partial

import pytest

from lightrag.llm_roles import RoleLLMConfig

from app.config import LLMChannelConfig, settings
from app.llm_client import unified_llm_for_role
from app.rag_registry import RagRegistry


class FakeRag:
    def __init__(self, **kwargs):
        self.kwargs = kwargs

    async def initialize_storages(self) -> None:
        pass

    async def finalize_storages(self) -> None:
        pass


@pytest.fixture
def _restore_channels():
    """组装读的是冻结单例 settings.llm_channels，测后恢复防泄漏（Stage 1 同款）。"""
    original = settings.llm_channels
    yield
    object.__setattr__(settings, "llm_channels", original)


def _install_channels(channels: tuple[LLMChannelConfig, ...]) -> None:
    object.__setattr__(settings, "llm_channels", channels)


def _make_channel(
    role: str,
    *,
    timeout: int | None = None,
    max_async: int | None = None,
) -> LLMChannelConfig:
    return LLMChannelConfig(
        role=role,
        binding="openai",
        model=f"{role}-ch-model",
        api_base=f"http://{role}-alt:8000/v1",
        api_key=f"sk-{role}-alt",
        timeout=timeout,
        max_async=max_async,
    )


async def _capture_light_rag_kwargs(monkeypatch) -> list[dict]:
    """替换 LightRAG 构造为捕获 kwargs 的假类，返回捕获列表。"""
    calls: list[FakeRag] = []

    def fake_light_rag(**kwargs):
        rag = FakeRag(**kwargs)
        calls.append(rag)
        return rag

    monkeypatch.setattr("app.rag_registry.LightRAG", fake_light_rag)
    return calls


def _make_registry() -> RagRegistry:
    return RagRegistry(
        lambda *a, **k: None,
        lambda texts: None,
    )


# ---------- 组装语义 ----------


async def test_zero_config_passes_no_role_configs(monkeypatch, _restore_channels):
    """零配置回归（验收 1）：无通道 → role_llm_configs 传 None，行为与现状一致。"""
    _install_channels(())
    calls = await _capture_light_rag_kwargs(monkeypatch)
    registry = _make_registry()

    await registry.get("ws-wiring-zero")

    assert calls[0].kwargs["role_llm_configs"] is None


async def test_extract_channel_wired_with_bound_partial(monkeypatch, _restore_channels):
    """配置 extract 通道：恰好一个键；func 是绑定 role="extract" 的 partial，
    max_async/timeout 原样透传（None 语义回落引擎默认）。"""
    _install_channels((_make_channel("extract", timeout=60, max_async=4),))
    calls = await _capture_light_rag_kwargs(monkeypatch)
    registry = _make_registry()

    await registry.get("ws-wiring-extract")

    configs = calls[0].kwargs["role_llm_configs"]
    assert set(configs) == {"extract"}
    cfg = configs["extract"]
    assert isinstance(cfg, RoleLLMConfig)
    assert isinstance(cfg.func, partial)
    assert cfg.func.func is unified_llm_for_role
    assert cfg.func.keywords == {"role": "extract"}
    assert (cfg.max_async, cfg.timeout) == (4, 60)
    # 未传的 kwargs 字段保持 None：引擎回落 llm_model_kwargs / base
    assert cfg.kwargs is None


async def test_partial_call_binds_role_positionally(monkeypatch, _restore_channels):
    """接线后的 partial 按引擎调用约定可用：prompt 位置传参 + 任意 kwargs 承接
    （hashing_kv/_priority/response_format/history_messages 全进 **kwargs）。"""
    _install_channels((_make_channel("extract"),))
    calls = await _capture_light_rag_kwargs(monkeypatch)
    seen: dict = {}

    async def fake_for_role(prompt, *, role, **kwargs):
        seen.update({"prompt": prompt, "role": role, "kwargs": kwargs})
        return "ok"

    # 先替换再 get：partial 在组装时按模块全局名解析，早绑会拿到真函数
    monkeypatch.setattr("app.rag_registry.unified_llm_for_role", fake_for_role)
    registry = _make_registry()
    await registry.get("ws-wiring-callable")

    func = calls[0].kwargs["role_llm_configs"]["extract"].func
    # 模拟引擎包装后的调用面（llm_roles.py _wrap_llm_role_func：partial 绑 hashing_kv）
    reply = await func(
        "hello",
        hashing_kv=None,
        history_messages=[{"role": "user", "content": "earlier"}],
        response_format={"type": "json_object"},
        _priority=8,
        keyword_extraction=True,
        stream=False,
    )
    assert reply == "ok"
    assert seen == {
        "prompt": "hello",
        "role": "extract",
        "kwargs": {
            "hashing_kv": None,
            "history_messages": [{"role": "user", "content": "earlier"}],
            "response_format": {"type": "json_object"},
            "_priority": 8,
            "keyword_extraction": True,
            "stream": False,
        },
    }


async def test_two_channels_leave_unconfigured_role_absent(monkeypatch, _restore_channels):
    """extract+query 同配（验收 5）：role_llm_configs 恰好两键，keyword 不在——
    引擎侧 keyword 回落 base llm_func。"""
    _install_channels((_make_channel("extract"), _make_channel("query")))
    calls = await _capture_light_rag_kwargs(monkeypatch)
    registry = _make_registry()

    await registry.get("ws-wiring-two")

    configs = calls[0].kwargs["role_llm_configs"]
    assert set(configs) == {"extract", "query"}
    assert configs["query"].func.keywords == {"role": "query"}
    assert "keyword" not in configs
    assert "vlm" not in configs


async def test_none_timeout_max_async_pass_through(monkeypatch, _restore_channels):
    """通道 timeout/max_async 缺省（None）→ 原样透传，引擎按默认语义处理不报错。"""
    _install_channels((_make_channel("keyword", timeout=None, max_async=None),))
    calls = await _capture_light_rag_kwargs(monkeypatch)
    registry = _make_registry()

    await registry.get("ws-wiring-none")

    cfg = calls[0].kwargs["role_llm_configs"]["keyword"]
    assert (cfg.timeout, cfg.max_async) == (None, None)
