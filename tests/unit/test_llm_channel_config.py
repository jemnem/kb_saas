"""MVP7.5 Stage 1 单测：LLM 角色通道配置（fail-fast）与角色包装转发。

config.py 是模块级单例（import 即 load_settings），这里直接测 load_settings
纯函数：monkeypatch 控制通道 env、断言返回值——不 reload 模块、settings
单例不被污染。wrapper 侧用 object.__setattr__ 临时替换冻结单例的
llm_channels（同 tests/check_llm_client.py 惯例），fixture 保证测后恢复。
"""

from __future__ import annotations

import pytest

from app.config import ConfigError, LLMChannelConfig, load_settings, settings
from app.llm_client import unified_llm_for_role

# 通道 env 全集（ROLE ∈ EXTRACT/KEYWORD/QUERY；vlm 本期不读——D2/D8）
_CHANNEL_ENVS = tuple(
    f"{prefix}{suffix}"
    for prefix in ("EXTRACT_", "KEYWORD_", "QUERY_")
    for suffix in (
        "_LLM_BINDING",
        "_LLM_MODEL",
        "_LLM_BINDING_HOST",
        "_LLM_BINDING_API_KEY",
        "_LLM_TIMEOUT",
        "_MAX_ASYNC_LLM",
    )
)


@pytest.fixture(autouse=True)
def _clean_channel_env(monkeypatch):
    """清理通道 env：真实 .env 未来配了通道也不能污染这里的零配置断言。"""
    for name in _CHANNEL_ENVS:
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def _restore_channels():
    """wrapper 测试临时改冻结单例 settings.llm_channels，测后恢复防泄漏。"""
    original = settings.llm_channels
    yield
    object.__setattr__(settings, "llm_channels", original)


def _install_channels(channels: tuple[LLMChannelConfig, ...]) -> None:
    object.__setattr__(settings, "llm_channels", channels)


def _make_channel(role: str, model: str = "ch-model") -> LLMChannelConfig:
    return LLMChannelConfig(
        role=role,
        binding="openai",
        model=model,
        api_base=f"http://{role}-alt:8000/v1",
        api_key=f"sk-{role}-alt",
        timeout=None,
        max_async=None,
    )


# ---------- config：通道读取与 fail-fast ----------


def test_zero_config_has_no_channels():
    """零配置回归（验收 1 前置）：三个通道 env 全未设 → llm_channels 为空。"""
    assert load_settings().llm_channels == ()


def test_half_config_missing_host_fails_fast(monkeypatch):
    """半配置事故（验收 2）：binding 已设但缺 host → 启动期报错且指名 env。"""
    monkeypatch.setenv("EXTRACT_LLM_BINDING", "openai")
    with pytest.raises(ConfigError) as exc:
        load_settings()
    message = str(exc.value)
    assert "EXTRACT_LLM_BINDING_HOST" in message
    assert "extract" in message


def test_half_config_reports_all_missing_envs(monkeypatch):
    """binding 已设但三项全缺 → 错误信息一次性列全三个缺失 env。"""
    monkeypatch.setenv("KEYWORD_LLM_BINDING", "openai")
    with pytest.raises(ConfigError) as exc:
        load_settings()
    message = str(exc.value)
    assert "KEYWORD_LLM_MODEL" in message
    assert "KEYWORD_LLM_BINDING_HOST" in message
    assert "KEYWORD_LLM_BINDING_API_KEY" in message


def test_full_channels_read_correctly(monkeypatch):
    """全配置：三个角色各自的 binding/model/host/key/timeout/max_async 正确入配置。"""
    plans = {
        "EXTRACT": ("cheap-model", "http://cheap:8000/v1", "sk-cheap", "60", "4"),
        "KEYWORD": ("kw-model", "http://kw:8000/v1", "sk-kw", None, None),
        "QUERY": ("pro-model", "http://pro:8000/v1", "sk-pro", "30", "2"),
    }
    for prefix, (model, host, key, timeout, max_async) in plans.items():
        monkeypatch.setenv(f"{prefix}_LLM_BINDING", "openai")
        monkeypatch.setenv(f"{prefix}_LLM_MODEL", model)
        monkeypatch.setenv(f"{prefix}_LLM_BINDING_HOST", host)
        monkeypatch.setenv(f"{prefix}_LLM_BINDING_API_KEY", key)
        if timeout is not None:
            monkeypatch.setenv(f"{prefix}_LLM_TIMEOUT", timeout)
        if max_async is not None:
            monkeypatch.setenv(f"{prefix}_MAX_ASYNC_LLM", max_async)

    channels = load_settings().llm_channels
    assert [c.role for c in channels] == ["extract", "keyword", "query"]

    extract, keyword, query = channels
    assert (extract.binding, extract.model, extract.api_base, extract.api_key) == (
        "openai", "cheap-model", "http://cheap:8000/v1", "sk-cheap",
    )
    assert (extract.timeout, extract.max_async) == (60, 4)
    assert (keyword.model, keyword.api_base, keyword.api_key) == ("kw-model", "http://kw:8000/v1", "sk-kw")
    assert (keyword.timeout, keyword.max_async) == (None, None)  # 可缺省 → None（引擎默认语义）
    assert (query.model, query.timeout, query.max_async) == ("pro-model", 30, 2)


def test_blank_values_mean_unset(monkeypatch):
    """空白值视同未设：binding 全空白/空串 → 通道不存在，不构造半配置对象。"""
    monkeypatch.setenv("EXTRACT_LLM_BINDING", "   ")
    monkeypatch.setenv("KEYWORD_LLM_BINDING", "")
    assert load_settings().llm_channels == ()


def test_blank_required_value_fails_fast(monkeypatch):
    """必填三项全空白视同未设 → 按缺失报错（不是静默半配置）。"""
    monkeypatch.setenv("QUERY_LLM_BINDING", "openai")
    monkeypatch.setenv("QUERY_LLM_BINDING_API_KEY", "   ")
    with pytest.raises(ConfigError) as exc:
        load_settings()
    assert "QUERY_LLM_BINDING_API_KEY" in str(exc.value)


def test_channel_values_are_stripped(monkeypatch):
    """已设 env 的值 strip 空白后入配置。"""
    monkeypatch.setenv("EXTRACT_LLM_BINDING", " openai ")
    monkeypatch.setenv("EXTRACT_LLM_MODEL", " cheap-model ")
    monkeypatch.setenv("EXTRACT_LLM_BINDING_HOST", " http://cheap:8000/v1 ")
    monkeypatch.setenv("EXTRACT_LLM_BINDING_API_KEY", " sk-cheap ")
    channel = load_settings().llm_channels[0]
    assert channel.binding == "openai"
    assert channel.model == "cheap-model"
    assert channel.api_base == "http://cheap:8000/v1"
    assert channel.api_key == "sk-cheap"


def test_non_integer_timeout_fails_fast(monkeypatch):
    """LLM_TIMEOUT 非整数 → ConfigError 且指名 env。"""
    monkeypatch.setenv("EXTRACT_LLM_BINDING", "openai")
    monkeypatch.setenv("EXTRACT_LLM_MODEL", "m")
    monkeypatch.setenv("EXTRACT_LLM_BINDING_HOST", "http://h")
    monkeypatch.setenv("EXTRACT_LLM_BINDING_API_KEY", "k")
    monkeypatch.setenv("EXTRACT_LLM_TIMEOUT", "abc")
    with pytest.raises(ConfigError) as exc:
        load_settings()
    assert "EXTRACT_LLM_TIMEOUT" in str(exc.value)


def test_non_integer_max_async_fails_fast(monkeypatch):
    """MAX_ASYNC_LLM 非整数 → ConfigError 且指名 env。"""
    monkeypatch.setenv("QUERY_LLM_BINDING", "openai")
    monkeypatch.setenv("QUERY_LLM_MODEL", "m")
    monkeypatch.setenv("QUERY_LLM_BINDING_HOST", "http://h")
    monkeypatch.setenv("QUERY_LLM_BINDING_API_KEY", "k")
    monkeypatch.setenv("QUERY_MAX_ASYNC_LLM", "4.5")
    with pytest.raises(ConfigError) as exc:
        load_settings()
    assert "QUERY_MAX_ASYNC_LLM" in str(exc.value)


def test_vlm_never_read(monkeypatch):
    """D2/D8：vlm 连读取都跳过——全套 VLM env 设齐也不产生任何通道。"""
    for suffix, value in (
        ("_LLM_BINDING", "openai"),
        ("_LLM_MODEL", "v-model"),
        ("_LLM_BINDING_HOST", "http://vlm:8000/v1"),
        ("_LLM_BINDING_API_KEY", "sk-vlm"),
        ("_LLM_TIMEOUT", "10"),
        ("_MAX_ASYNC_LLM", "2"),
    ):
        monkeypatch.setenv(f"VLM{suffix}", value)
    assert load_settings().llm_channels == ()


# ---------- llm_client：角色包装转发 ----------


async def test_wrapper_forwards_to_unified_llm_when_unconfigured(monkeypatch, _restore_channels):
    """零配置（验收 1）：未配置通道 → 原样转发 unified_llm（主配置），role 作标签随行。"""
    _install_channels(())
    calls: list[tuple] = []

    async def fake_unified_llm(prompt, *, role=None, **kwargs):
        calls.append((prompt, role, kwargs))
        return "ok"

    monkeypatch.setattr("app.llm_client.unified_llm", fake_unified_llm)

    result = await unified_llm_for_role("hi", role="extract", temperature=0.1)
    assert result == "ok"
    assert calls == [("hi", "extract", {"temperature": 0.1})]


async def test_wrapper_uses_channel_client_when_configured(monkeypatch, _restore_channels):
    """已配置通道 → per-channel 客户端 + 通道 model，核心流程与 unified_llm 同一实现。"""
    channel = _make_channel("extract", "cheap-model")
    _install_channels((channel,))
    captured: dict = {}
    fake_client = object()

    def fake_channel_client(*, role, api_base, api_key, model):
        captured["client_kwargs"] = (role, api_base, api_key, model)
        return fake_client

    async def fake_core(prompt, *, client, model, system_prompt=None, history_messages=None, timeout_seconds=None, role=None, **kwargs):
        captured["core"] = (prompt, client, model, role, kwargs)
        return "channel-ok"

    monkeypatch.setattr("app.llm_client.get_channel_client", fake_channel_client)
    monkeypatch.setattr("app.llm_client._unified_llm_text", fake_core)

    result = await unified_llm_for_role("hi", role="extract")
    assert result == "channel-ok"
    assert captured["client_kwargs"] == (
        "extract", channel.api_base, channel.api_key, "cheap-model",
    )
    assert captured["core"] == ("hi", fake_client, "cheap-model", "extract", {})


async def test_wrapper_unconfigured_ignores_other_role_channels(monkeypatch, _restore_channels):
    """只配 extract 时：keyword 调用仍走主配置（通道按 role 精确匹配）。"""
    _install_channels((_make_channel("extract"),))
    seen_roles: list[str | None] = []

    async def fake_unified_llm(prompt, *, role=None, **kwargs):
        seen_roles.append(role)
        return "main"

    monkeypatch.setattr("app.llm_client.unified_llm", fake_unified_llm)

    assert await unified_llm_for_role("hi", role="keyword") == "main"
    assert seen_roles == ["keyword"]


async def test_wrapper_stream_uses_channel(monkeypatch, _restore_channels):
    """流式 + 已配置通道：分流走通道 client/model，system_prompt 显式解包不再滞留 kwargs。"""
    channel = _make_channel("query")
    _install_channels((channel,))
    captured: dict = {}
    fake_client = object()
    sentinel = object()

    def fake_channel_client(*, role, api_base, api_key, model):
        return fake_client

    def fake_stream(prompt, system_prompt=None, history_messages=None, *, client=None, model=None, role=None, **kwargs):
        captured["stream"] = (prompt, system_prompt, client, model, role, kwargs)
        return sentinel

    monkeypatch.setattr("app.llm_client.get_channel_client", fake_channel_client)
    monkeypatch.setattr("app.llm_client.unified_llm_stream", fake_stream)

    result = await unified_llm_for_role(
        "hi", role="query", stream=True, system_prompt="sys", keyword_extraction=True,
    )
    assert result is sentinel
    prompt, system_prompt, client, model, role, kwargs = captured["stream"]
    assert (prompt, system_prompt, client, model, role) == ("hi", "sys", fake_client, "ch-model", "query")
    assert kwargs == {"keyword_extraction": True}  # stream 键已弹出，不透传给供应商


def test_channel_client_cached_per_key():
    """per-channel 客户端按 (role, base, key, model) 缓存：同键单例、异键隔离。"""
    from app import llm_client

    key = ("extract", "http://cache-test", "sk-ct", "m-ct")
    llm_client._channel_clients.pop(key, None)
    try:
        first = llm_client.get_channel_client(role="extract", api_base="http://cache-test", api_key="sk-ct", model="m-ct")
        second = llm_client.get_channel_client(role="extract", api_base="http://cache-test", api_key="sk-ct", model="m-ct")
        assert first is second
        other = llm_client.get_channel_client(role="keyword", api_base="http://cache-test", api_key="sk-ct", model="m-ct")
        assert other is not first
    finally:
        llm_client._channel_clients.pop(key, None)
