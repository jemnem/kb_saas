"""MVP3 功能三（回答溯源后端）测试：citations 构建 / 关键词预置 / 快照落库与回放。

不调 LLM：两段式第一段用 FakeRAG（aquery_data 返回形态对齐引擎 1.5.8 的
{status, data, metadata:{keywords}}）；落库与历史回放走真实测试库。
关键词预置断言是本阶段的回归锁——漏了不会报错，只会多烧一次 LLM 抽取。
"""

from __future__ import annotations

import json
import uuid

import httpx
import pytest

from app.services import query_service


class FakeRAG:
    def __init__(self, aquery_data_impl=None, aquery_impl=None):
        self._aquery_data_impl = aquery_data_impl
        self._aquery_impl = aquery_impl
        self.calls = {"aquery_data": 0, "aquery": 0}

    async def aquery_data(self, query, param=None):
        self.calls["aquery_data"] += 1
        if self._aquery_data_impl is None:
            raise AssertionError("不应调用 aquery_data")
        return self._aquery_data_impl(query, param)

    async def aquery(self, query, param=None):
        self.calls["aquery"] += 1
        return self._aquery_impl(query, param) if self._aquery_impl else ""


_RAW_FULL = {
    "status": "success",
    "data": {
        "chunks": [
            {"chunk_id": "c1", "file_path": "a.md", "content": "x" * 800},
        ],
        "entities": [
            {"entity_name": "限流", "entity_type": "concept",
             "description": "y" * 500, "source_id": "c1"},
        ],
        "relationships": [
            {"src_id": "限流", "tgt_id": "配额", "keywords": "属于",
             "description": "z" * 500, "source_id": "c1"},
        ],
    },
    "metadata": {"mode": "mix", "keywords": {"high_level": ["限流策略"], "low_level": ["限流"]}},
}


class FakeRegistry:
    """retrieve_citations 只用 registry.busy 包裹引擎调用——busy 生命周期内
    禁止空闲淘汰。这里用空上下文管理器即可验证调用序列。"""

    def __init__(self):
        self.busy_entered = 0

    def busy(self, workspace):
        reg = self

        class _Ctx:
            async def __aenter__(self):
                reg.busy_entered += 1
                return reg

            async def __aexit__(self, *a):
                reg.busy_entered -= 1
                return False

        return _Ctx()


def test_build_citations_contract():
    """结构契约：字段名 / 截断上限 / 无材料 → None。"""
    cits = query_service.build_citations(_RAW_FULL)
    assert cits is not None
    assert cits["chunks"][0]["chunk_id"] == "c1"
    assert len(cits["chunks"][0]["snippet"]) == 600  # 600 字截断
    assert cits["entities"][0]["entity_name"] == "限流"
    assert len(cits["entities"][0]["description"]) == 400  # 400 字截断
    assert cits["relationships"][0]["src"] == "限流" and cits["relationships"][0]["tgt"] == "配额"
    assert cits["relationships"][0]["keywords"] == "属于"
    assert cits["relationships"][0]["source_id"] == "c1"
    # naive（纯向量）：只有 chunks
    naive = query_service.build_citations({"data": {"chunks": _RAW_FULL["data"]["chunks"]}})
    assert naive["chunks"] and naive["entities"] == [] and naive["relationships"] == []
    # 空数据 → None（直答/缓存命中：不发 citations 事件、落库 NULL）
    assert query_service.build_citations({"status": "success", "data": {}}) is None
    assert query_service.build_citations({}) is None


async def test_retrieve_citations_presets_keywords():
    """两段式：第一段取材料 + 关键词回填 param（第二段跳过抽取的关键）。"""
    rag = FakeRAG(aquery_data_impl=lambda q, p: dict(_RAW_FULL))
    registry = FakeRegistry()
    opts = query_service.QueryOptions(mode="mix", top_k="standard")
    cits, param = await query_service.retrieve_citations(
        registry, rag, "ws", "什么是限流？", [], opts
    )
    assert cits is not None and cits["chunks"][0]["chunk_id"] == "c1"
    assert param.hl_keywords == ["限流策略"]  # 预置 → 第二段不再抽取
    assert param.ll_keywords == ["限流"]
    assert registry.busy_entered == 0  # busy 上下文已退出（进出相抵）


async def test_retrieve_citations_bypass_and_failure():
    """bypass：无检索过程（aquery_data 不被调）；引擎抛错：不阻断回答。"""
    # bypass
    rag = FakeRAG(aquery_data_impl=lambda q, p: (_ for _ in ()).throw(AssertionError("bypass 不该检索")))
    cits, param = await query_service.retrieve_citations(
        FakeRegistry(), rag, "ws", "hi", [], query_service.QueryOptions(mode="bypass")
    )
    assert cits is None and param.hl_keywords == []
    # 引擎失败 → (None, param)，第二段自己抽取关键词兜底
    rag2 = FakeRAG(aquery_data_impl=lambda q, p: (_ for _ in ()).throw(RuntimeError("boom")))
    cits2, param2 = await query_service.retrieve_citations(
        FakeRegistry(), rag2, "ws", "hi", [], query_service.QueryOptions(mode="mix")
    )
    assert cits2 is None and param2.hl_keywords == []


async def test_citations_persist_and_replay(client, app_runtime, owner):
    """快照落库 → 历史消息接口回放 citations（JSONB str → dict 解析）。"""
    _app, pool = app_runtime
    H = owner["headers"]
    r = await client.post("/kb", headers=H, json={"name": "溯源回放库", "language": "en"})
    kb_id = r.json()["id"]
    from app.repos import conversation_repo

    conv_id = await conversation_repo.ensure_session(
        pool, tenant_id=owner["tenant_id"], user_id=owner["user_id"],
        kb_id=kb_id, session_id=None,
    )
    cits = query_service.build_citations(_RAW_FULL)
    await conversation_repo.save_message(
        pool, conversation_id=conv_id, role="user", content="什么是限流？"
    )
    await conversation_repo.save_message(
        pool, conversation_id=conv_id, role="assistant", content="限流是…", citations=cits
    )
    rows = await conversation_repo.list_messages(pool, conversation_id=conv_id)
    assert rows[0]["citations"] is None  # user 消息恒 NULL
    assert isinstance(rows[1]["citations"], str)  # asyncpg 读回 str（踩坑位）

    r = await client.get(f"/kb/{kb_id}/sessions/{conv_id}/messages", headers=H)
    assert r.status_code == 200
    msgs = r.json()
    assert msgs[0]["citations"] is None  # user 消息恒无材料
    assert msgs[1]["citations"]["chunks"][0]["chunk_id"] == "c1"  # 回放已是 dict
    assert msgs[1]["citations"]["entities"][0]["entity_name"] == "限流"
