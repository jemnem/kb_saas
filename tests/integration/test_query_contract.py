"""Stage 3（MVP2 配置体系）集成契约测试：白名单 422 + history 轮数参数化。

422 在请求体解析阶段就拒绝（先于限流/配额/LLM），零模型成本；
history 轮数走 build_context 直查库验证，不烧 LLM。

Stage 6 增补 SSE 事件序列契约锁：SSE 重构为"订阅转发"后事件名/顺序/字段名
必须一字不改（Web 前端 src/web/src/api/chat.ts 按此解析，是隐式协议）。
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timedelta, timezone

import httpx


async def _new_kb(client: httpx.AsyncClient, headers: dict, name: str) -> str:
    r = await client.post("/kb", headers=headers, json={"name": name, "language": "en"})
    assert r.status_code == 201, r.text
    return r.json()["id"]


async def test_query_in_whitelist_422(client, owner):
    """非法枚举/裸数字/越界 user_prompt 全部 422，且发生在限流配额之前。"""
    H = owner["headers"]
    kb_id = await _new_kb(client, H, "契约校验库")
    base = f"/kb/{kb_id}/query"

    cases = [
        {"query": "测试", "mode": "wrong"},                    # 非法 mode
        {"query": "测试", "history_turns": 21},                # 超出 0–20 范围
        {"query": "测试", "history_turns": -1},                # 负数
        {"query": "测试", "top_k": "huge"},                    # 非法档位
        {"query": "测试", "top_k": 500},                       # 超出 10–200 范围
        {"query": "测试", "top_k": 5},                         # 低于范围下限
        {"query": "测试", "chunk_top_k": "huge"},              # 非法档位
        {"query": "测试", "chunk_top_k": 51},                  # 超出 1–50 范围
        {"query": "测试", "max_total_tokens": 500},            # 低于 1000
        {"query": "测试", "max_total_tokens": 40000},          # 超出 30000
        {"query": "测试", "response_type": "要点"},            # 应传引擎枚举值
        {"query": "测试", "user_prompt": "x" * 501},           # 超过 500 字
    ]
    for body in cases:
        r = await client.post(base, headers=H, json=body)
        assert r.status_code == 422, f"{body} 预期 422，实际 {r.status_code} {r.text[:120]}"
    # 范围内自定义整数合法放行（不再要求档位标识）——放行语义由单元层
    # QueryIn 模型验证覆盖（test_query_config.py），避免真实 POST 烧 LLM。


async def test_build_context_history_turns(client, app_runtime, owner):
    """history_turns 参数化注入：0 = 无记忆；默认 5 轮 = MVP1 的 10 条。"""
    _app, pool = app_runtime
    from app.services import query_service

    kb_id = await _new_kb(client, owner["headers"], "历史轮数库")
    # MVP3 会话实体化：先登记会话行，消息挂 conversation_id
    conv_id = str(
        await pool.fetchval(
            "INSERT INTO conversation_session (tenant_id, user_id, kb_id) "
            "VALUES ($1, $2::uuid, $3::uuid) RETURNING id",
            uuid.UUID(owner["tenant_id"]), uuid.UUID(owner["user_id"]), uuid.UUID(kb_id),
        )
    )
    base = datetime.now(timezone.utc) - timedelta(hours=1)
    # 播种 6 轮（12 条）
    for i in range(6):
        t = base + timedelta(seconds=i * 10)
        for role, ts in (("user", t), ("assistant", t + timedelta(seconds=2))):
            await pool.execute(
                "INSERT INTO conversation_message "
                "(conversation_id, role, content, created_at) "
                "VALUES ($1::uuid, $2, $3, $4)",
                conv_id, role, f"{role}-{i}", ts,
            )

    kw = dict(tenant_id=owner["tenant_id"], user_id=owner["user_id"], kb_id=kb_id)
    # 缺省 = 5 轮 = 10 条（与 MVP1 固定注入一致）
    ctx = await query_service.build_context(pool, session_id=conv_id, **kw)
    assert len(ctx.history) == 10
    assert ctx.history[0]["content"] == "user-1"  # 截取最近 10 条：第 1 轮被挤掉
    # 0 轮 = 无记忆
    ctx = await query_service.build_context(pool, session_id=conv_id,
                                            history_turns=0, **kw)
    assert ctx.history == []
    # 3 轮 = 6 条
    ctx = await query_service.build_context(pool, session_id=conv_id,
                                            history_turns=3, **kw)
    assert len(ctx.history) == 6


async def test_sse_event_contract_sequence(client, app_runtime, owner, monkeypatch):
    """SSE 事件契约锁（Stage 6 重构回归）：meta → citations → token×N → done。

    事件名、顺序与字段名是 Web 前端的隐式协议（chat.ts 逐事件分发），
    重构为订阅转发后一字不改；citations 结构与落库快照同构。
    """
    from app.services import query_service

    _app, _pool = app_runtime
    registry = _app.state.registry

    async def fake_get(ws):
        return None

    async def fake_citations(registry, rag, workspace, query, history, opts=None):
        cits = {
            "chunks": [{"chunk_id": "c1", "file_path": "a.md", "snippet": "s"}],
            "entities": [], "relationships": [],
        }
        return cits, query_service.build_query_param(opts, history)

    async def fake_stream(registry, rag, workspace, query, param):
        for t in ("你好，", "这是", "回答"):
            yield t

    monkeypatch.setattr(registry, "get", fake_get)
    monkeypatch.setattr(query_service, "retrieve_citations", fake_citations)
    monkeypatch.setattr(query_service, "stream_answer", fake_stream)

    kb_id = await _new_kb(client, owner["headers"], "SSE 契约锁库")
    events: list[tuple[str, dict]] = []
    async with client.stream(
        "POST", f"/kb/{kb_id}/query", headers=owner["headers"], json={"query": "契约"}
    ) as resp:
        assert resp.status_code == 200
        assert resp.headers["content-type"].startswith("text/event-stream")
        ev = None
        async for line in resp.aiter_lines():
            if line.startswith("event: "):
                ev = line[7:]
            elif line.startswith("data: ") and ev:
                events.append((ev, json.loads(line[6:])))
                ev = None

    seq = [e for e, _ in events]
    assert seq == ["meta", "citations", "token", "token", "token", "done"], seq
    # 字段名一字不改
    assert set(events[0][1]) == {"session_id"}
    assert events[1][1]["chunks"][0]["chunk_id"] == "c1"
    tokens = [p["content"] for e, p in events if e == "token"]
    assert tokens == ["你好，", "这是", "回答"]
    sid = events[0][1]["session_id"]
    assert events[-1] == ("done", {"session_id": sid})
    # done 会话即 meta 会话（客户端凭 meta 续会话的契约基础）
    r = await client.get(f"/kb/{kb_id}/sessions/{sid}/messages", headers=owner["headers"])
    assert r.status_code == 200
    msgs = r.json()
    assert [m["role"] for m in msgs] == ["user", "assistant"]
    assert msgs[1]["content"] == "你好，这是回答"
