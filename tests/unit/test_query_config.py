"""Stage 3（MVP2 配置体系）单元测试：QueryParam 组装与档位映射。

不触引擎不触库：build_query_param 是纯函数，缺省全等回归在这里锁死。
"""

from __future__ import annotations

from lightrag.base import QueryParam

from app.services.query_service import (
    BUDGET_GEARS,
    CHUNK_TOP_K_GEARS,
    TOP_K_GEARS,
    QueryOptions,
    build_query_param,
)

HISTORY = [{"role": "user", "content": "问"}, {"role": "assistant", "content": "答"}]


def test_default_is_engine_default():
    """缺省全等回归：opts=None 时与 MVP1 手写 QueryParam(mode=mix) 完全一致。"""
    p = build_query_param(None, HISTORY)
    baseline = QueryParam(mode="mix", stream=True, conversation_history=HISTORY)
    for f in ("mode", "stream", "top_k", "chunk_top_k", "max_total_tokens",
              "max_entity_tokens", "max_relation_tokens", "response_type",
              "user_prompt", "conversation_history"):
        assert getattr(p, f) == getattr(baseline, f), f


def test_gears_map_to_engine_numbers():
    """档位标识 → 引擎数值（MVP2 §3.2 定稿映射）。"""
    p = build_query_param(
        QueryOptions(top_k="wide", chunk_top_k="many", max_total_tokens="lean"),
        HISTORY,
    )
    assert p.top_k == TOP_K_GEARS["wide"] == 100
    assert p.chunk_top_k == CHUNK_TOP_K_GEARS["many"] == 24
    assert p.max_total_tokens == BUDGET_GEARS["lean"] == 3000
    # 图谱配比随预算按比例派生：3000/30000 = 0.1 → entity 600 / relation 800
    assert p.max_entity_tokens == 600
    assert p.max_relation_tokens == 800


def test_custom_numbers_pass_through():
    """UX v2：自定义整数原样透传（档位与自定义并存）。"""
    p = build_query_param(
        QueryOptions(top_k=80, chunk_top_k=16, max_total_tokens=12000), HISTORY
    )
    assert p.top_k == 80
    assert p.chunk_top_k == 16
    assert p.max_total_tokens == 12000
    # 图谱配比按自定义预算同比例派生：12000/30000 = 0.4
    assert p.max_entity_tokens == 2400
    assert p.max_relation_tokens == 3200


def test_query_in_accepts_custom_numbers_in_range():
    """入口模型：范围内自定义整数与档位标识都合法（含边界值）。"""
    from app.routers.query import QueryIn

    legal = [
        {"query": "测试", "history_turns": 0},
        {"query": "测试", "history_turns": 20},
        {"query": "测试", "top_k": 10},
        {"query": "测试", "top_k": 200},
        {"query": "测试", "top_k": "narrow"},
        {"query": "测试", "chunk_top_k": 1},
        {"query": "测试", "chunk_top_k": 50},
        {"query": "测试", "max_total_tokens": 1000},
        {"query": "测试", "max_total_tokens": 30000},
        {"query": "测试", "max_total_tokens": "balanced"},
    ]
    for body in legal:
        assert QueryIn(**body), body


def test_budget_rich_derives_proportionally():
    """详尽档 8000：配比同比例放大且不得超过预算。"""
    p = build_query_param(QueryOptions(max_total_tokens="rich"), HISTORY)
    assert p.max_total_tokens == 8000
    assert p.max_entity_tokens == 1600
    assert p.max_relation_tokens == 2133
    assert p.max_entity_tokens + p.max_relation_tokens < 8000


def test_budget_balanced_keeps_engine_default():
    """平衡档 = 引擎默认：不设任何 token 字段。"""
    p = build_query_param(QueryOptions(max_total_tokens="balanced"), HISTORY)
    assert p.max_total_tokens == 30000
    assert p.max_entity_tokens == 6000
    assert p.max_relation_tokens == 8000


def test_bypass_short_circuits_search_gears():
    """直答模式：检索类档位/自定义数值显式短路，不传给引擎。"""
    p = build_query_param(
        QueryOptions(mode="bypass", top_k="wide", chunk_top_k=24,
                     max_total_tokens=8000),
        HISTORY,
    )
    assert p.mode == "bypass"
    assert p.top_k == 40  # 引擎默认，档位未生效
    assert p.chunk_top_k == 20
    assert p.max_total_tokens == 30000


def test_user_prompt_and_response_type_pass_through():
    """常用层透传：response_type 枚举与自定义要求直达引擎字段。"""
    p = build_query_param(
        QueryOptions(response_type="Bullet Points", user_prompt="用表格对比"),
        HISTORY,
    )
    assert p.response_type == "Bullet Points"
    assert p.user_prompt == "用表格对比"
    assert p.mode == "mix"  # 未改动的字段维持现值
