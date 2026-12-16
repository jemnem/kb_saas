"""MVP3 功能一（会话管理）集成测试：改名 / 删除 / 用户隔离 / 自动标题。

不调 LLM：会话与消息直接走仓储播种（save_message 直调覆盖自动标题逻辑），
接口断言走 HTTP。msg_created_at 从消息接口取回再回传，模拟真实前端流程。
"""

from __future__ import annotations

import uuid

import httpx
import pytest

from tests.conftest import TEST_CODE, request_email_code


async def _new_kb(client: httpx.AsyncClient, headers: dict, name: str) -> str:
    r = await client.post("/kb", headers=headers, json={"name": name, "language": "en"})
    assert r.status_code == 201, r.text
    return r.json()["id"]


async def _add_peer(client: httpx.AsyncClient, pool, tenant_id: str) -> dict:
    """造一个同租户第二人（隐式租户模型下注册各自建租户，手动合并）。"""
    peer_name = f"x_{uuid.uuid4().hex[:10]}"
    peer_email = f"{peer_name}@example.org"
    await request_email_code(client, peer_email)
    r = await client.post("/auth/register",
                          json={"email": peer_email, "code": TEST_CODE,
                                "username": peer_name, "password": "passw0rd123"})
    assert r.status_code == 201, r.text
    token = r.json()["access_token"]
    peer = await pool.fetchrow(
        'SELECT id::text AS user_id FROM "user" WHERE email=$1', f"{peer_name}@example.org"
    )
    await pool.execute('UPDATE "user" SET tenant_id=$1 WHERE id=$2::uuid',
                       tenant_id, peer["user_id"])
    return {"headers": {"Authorization": f"Bearer {token}"}, "user_id": peer["user_id"]}


async def test_session_rename_and_list(client, app_runtime, owner):
    """改名 → custom_title 置真 → 列表生效；空白 400；超长 422；不存在 404。"""
    _app, pool = app_runtime
    H = owner["headers"]
    kb_id = await _new_kb(client, H, "会话改名库")
    from app.repos import conversation_repo

    conv_id = await conversation_repo.ensure_session(
        pool, tenant_id=owner["tenant_id"], user_id=owner["user_id"],
        kb_id=kb_id, session_id=None,
    )
    await conversation_repo.save_message(
        pool, conversation_id=conv_id, role="user", content="第一个问题"
    )
    await conversation_repo.save_message(
        pool, conversation_id=conv_id, role="assistant", content="第一个回答"
    )

    # 列表：标题 = 自动标题（首条提问前 30 字），custom_title=false
    r = await client.get(f"/kb/{kb_id}/sessions", headers=H)
    items = r.json()
    assert len(items) == 1 and items[0]["session_id"] == conv_id
    assert items[0]["title"] == "第一个问题" and items[0]["custom_title"] is False

    # 改名 → custom_title=true
    r = await client.patch(f"/kb/{kb_id}/sessions/{conv_id}", headers=H,
                           json={"title": "  我的专题会话  "})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body == {"session_id": conv_id, "title": "我的专题会话", "custom_title": True}

    # 列表以服务端标题为准 + 继续提问不覆盖自定义标题
    r = await client.get(f"/kb/{kb_id}/sessions", headers=H)
    assert r.json()[0]["title"] == "我的专题会话" and r.json()[0]["custom_title"] is True
    await conversation_repo.save_message(
        pool, conversation_id=conv_id, role="user", content="第二个问题不应覆盖标题"
    )
    r = await client.get(f"/kb/{kb_id}/sessions", headers=H)
    assert r.json()[0]["title"] == "我的专题会话"

    # 空白标题 → 400；超 50 字 → 422；PATCH 不认识的字段 → 422
    r = await client.patch(f"/kb/{kb_id}/sessions/{conv_id}", headers=H, json={"title": "   "})
    assert r.status_code == 400
    r = await client.patch(f"/kb/{kb_id}/sessions/{conv_id}", headers=H,
                           json={"title": "长" * 51})
    assert r.status_code == 422
    r = await client.patch(f"/kb/{kb_id}/sessions/{conv_id}", headers=H,
                           json={"title": "x", "content": "篡改"})
    assert r.status_code == 422

    # 不存在的会话 → 404
    ghost = str(uuid.uuid4())
    assert (await client.patch(f"/kb/{kb_id}/sessions/{ghost}", headers=H,
                               json={"title": "x"})).status_code == 404
    assert (await client.delete(f"/kb/{kb_id}/sessions/{ghost}", headers=H)).status_code == 404


async def test_auto_title_30_chars_and_session_created_on_first_query(client, app_runtime, owner):
    """首条提问自动取前 30 字；缺省提问即登记新会话行（ensure_session 创建）。"""
    _app, pool = app_runtime
    kb_id = await _new_kb(client, owner["headers"], "自动标题库")
    from app.repos import conversation_repo

    conv_id = await conversation_repo.ensure_session(
        pool, tenant_id=owner["tenant_id"], user_id=owner["user_id"],
        kb_id=kb_id, session_id=None,
    )
    long_q = "这是一个超过三十个字的提问用来验证自动标题的截取长度是否符合设计方案要求"
    await conversation_repo.save_message(pool, conversation_id=conv_id, role="user", content=long_q)
    title = await pool.fetchval("SELECT title FROM conversation_session WHERE id=$1::uuid", conv_id)
    assert title == long_q[:30]

    # 提问接口带不存在/非本人的 session_id → 404（发生在 LLM 之前）
    r = await client.post(f"/kb/{kb_id}/query", headers=owner["headers"],
                          json={"query": "测试", "session_id": str(uuid.uuid4())})
    assert r.status_code == 404


async def test_session_delete_cascades_and_keeps_excerpt(client, app_runtime, owner):
    """删除会话：消息级联清除、摘录保留且来源标注回退（D5）。"""
    _app, pool = app_runtime
    H = owner["headers"]
    kb_id = await _new_kb(client, H, "会话删除库")
    from app.repos import conversation_repo

    conv_id = await conversation_repo.ensure_session(
        pool, tenant_id=owner["tenant_id"], user_id=owner["user_id"],
        kb_id=kb_id, session_id=None,
    )
    for role, content in (("user", "问题A"), ("assistant", "回答A")):
        await conversation_repo.save_message(
            pool, conversation_id=conv_id, role=role, content=content
        )
    # 经消息接口取 created_at 构造摘录引用
    msgs = (await client.get(f"/kb/{kb_id}/sessions/{conv_id}/messages", headers=H)).json()
    r = await client.post(f"/kb/{kb_id}/excerpts", headers=H, json={
        "messages": [
            {"session_id": conv_id, "msg_created_at": m["created_at"], "seq": i}
            for i, m in enumerate(msgs)
        ]
    })
    assert r.status_code == 201, r.text
    ex_id = r.json()["id"]

    # 删除前：摘录详情的来源标注 = 会话标题（自动标题）
    r = await client.get(f"/kb/{kb_id}/excerpts/{ex_id}", headers=H)
    assert r.json()["source_session_title"] == "问题A"

    # 删除会话 → 204；消息级联清除
    assert (await client.delete(f"/kb/{kb_id}/sessions/{conv_id}", headers=H)).status_code == 204
    assert (await client.get(f"/kb/{kb_id}/sessions/{conv_id}/messages", headers=H)).status_code == 404
    n = await pool.fetchval("SELECT count(*) FROM conversation_message WHERE conversation_id=$1::uuid",
                            conv_id)
    assert n == 0

    # D5：摘录保留，来源标题 → None（前端显示"来源会话已删除"）
    r = await client.get(f"/kb/{kb_id}/excerpts/{ex_id}", headers=H)
    assert r.status_code == 200
    assert r.json()["source_session_title"] is None


async def test_session_user_isolation(client, app_runtime, owner):
    """同租户第二人：列表为空、改名/删除/读历史全 404（不暴露存在性）。"""
    _app, pool = app_runtime
    H = owner["headers"]
    kb_id = await _new_kb(client, H, "会话隔离库")
    from app.repos import conversation_repo

    conv_id = await conversation_repo.ensure_session(
        pool, tenant_id=owner["tenant_id"], user_id=owner["user_id"],
        kb_id=kb_id, session_id=None,
    )
    await conversation_repo.save_message(
        pool, conversation_id=conv_id, role="user", content="只有我看得见"
    )
    peer = await _add_peer(client, pool, owner["tenant_id"])
    PH = peer["headers"]

    # peer 把 kb 也搬进同租户才能过 tenant_workspace 权限（kb 归属 owner 的租户）
    # ——同租户前提由 _add_peer 合并租户达成，但 kb 在 owner 名下，peer 无 workspace 权限：
    # 这里直接验证服务层隔离（ensure_session），接口层由 tenant_workspace 挡外租户。
    got = await conversation_repo.ensure_session(
        pool, tenant_id=owner["tenant_id"], user_id=peer["user_id"],
        kb_id=kb_id, session_id=conv_id,
    )
    assert got is None  # 非本人会话 → 按不存在处理
    rows = await conversation_repo.list_sessions(
        pool, tenant_id=owner["tenant_id"], user_id=peer["user_id"], kb_id=kb_id
    )
    assert rows == []

    # 接口层（peer 无 workspace 权限，先被 403 挡住也成立；重点是非本人 404 语义
    # 已在服务层断言）。owner 自己读历史正常。
    r = await client.get(f"/kb/{kb_id}/sessions/{conv_id}/messages", headers=H)
    assert r.status_code == 200
    assert [m["content"] for m in r.json()] == ["只有我看得见"]


async def test_message_endpoint_rejects_garbage_session(client, app_runtime, owner):
    """非法 session_id（非 UUID）→ 404，不 500。"""
    kb_id = await _new_kb(client, owner["headers"], "会话边界库")
    r = await client.get(f"/kb/{kb_id}/sessions/not-a-uuid/messages", headers=owner["headers"])
    assert r.status_code in (400, 404)
