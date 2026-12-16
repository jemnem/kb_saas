"""RagRegistry KB 语言接线（MVP7）单测：addon_params 注入与实例固化语义。

只 mock 引擎构造（LightRAG 类替换为捕获 kwargs 的假类），注册表其余逻辑
（锁、登记、续期）必须是真的。语言只在实例首次创建时生效——二次 get
不重建实例，即使 lookup 结果已变（KB 内语言全生命周期统一的回归锁）。
"""

from __future__ import annotations

import pytest

from app.rag_registry import RagRegistry


class FakeRag:
    def __init__(self, **kwargs):
        self.kwargs = kwargs

    async def initialize_storages(self) -> None:
        pass

    async def finalize_storages(self) -> None:
        pass


def _make_registry(monkeypatch, lookup_result: str | None):
    """替换 LightRAG 构造为捕获类；lookup 固定返回 lookup_result。"""
    calls: list[FakeRag] = []

    def fake_light_rag(**kwargs):
        rag = FakeRag(**kwargs)
        calls.append(rag)
        return rag

    async def fake_lookup(workspace: str) -> str | None:
        return lookup_result

    monkeypatch.setattr("app.rag_registry.LightRAG", fake_light_rag)
    registry = RagRegistry(
        lambda *a, **k: None,
        lambda texts: None,
        language_lookup=fake_lookup,
    )
    return registry, calls


async def test_zh_kb_instance_gets_chinese_addon_params(monkeypatch):
    registry, calls = _make_registry(monkeypatch, "zh")
    rag = await registry.get("ws-lang-zh")
    assert calls == [rag]
    assert rag.kwargs["addon_params"] == {"language": "简体中文"}


async def test_en_kb_instance_gets_english_addon_params(monkeypatch):
    registry, calls = _make_registry(monkeypatch, "en")
    rag = await registry.get("ws-lang-en")
    assert rag.kwargs["addon_params"] == {"language": "English"}


async def test_unknown_language_falls_back_to_engine_default(monkeypatch):
    """lookup 未命中（None）→ 不传 addon_params，引擎回落默认英文。"""
    registry, calls = _make_registry(monkeypatch, None)
    rag = await registry.get("ws-lang-none")
    assert rag.kwargs["addon_params"] is None


async def test_language_fixed_on_reuse(monkeypatch):
    """语言固化：首次按 zh 创建后，即使 lookup 改口也复用同一实例不重建。

    真实系统中 kb.language 不可改（D2），这里防的是误用路径——语言漂移
    会导致同一概念劈成两个不合并的节点。
    """
    registry, calls = _make_registry(monkeypatch, "zh")
    first = await registry.get("ws-lang-fixed")

    async def drifted(workspace: str) -> str | None:
        return "en"

    registry._language_lookup = drifted
    second = await registry.get("ws-lang-fixed")
    assert first is second
    assert len(calls) == 1
    assert calls[0].kwargs["addon_params"] == {"language": "简体中文"}
