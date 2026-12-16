"""Stage 1（MVP2 摘录收藏）集成测试：五接口 + 边界 + 跨用户 404。

不调 LLM：会话消息直接播种到 conversation_message（显式 created_at——
同事务 now() 是同一时刻，会让时间定位失效），摘录链路本身纯数据库。
msg_created_at 从会话消息接口取回再回传，模拟真实前端流程。
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import httpx

from tests.conftest import TEST_CODE, request_email_code


async def _seed_session(
    pool, tenant_id: str, user_id: str, kb_id: str, turns: list[tuple[str, str]]
) -> str:
    """播种一问一答轮次（每条显式 created_at，保证时间定位唯一）。

    MVP3 会话实体化：先登记会话行，返回 conversation_session.id。"""
    conv_id = str(
        await pool.fetchval(
            "INSERT INTO conversation_session (tenant_id, user_id, kb_id) "
            "VALUES ($1::uuid, $2::uuid, $3::uuid) RETURNING id",
            uuid.UUID(tenant_id), uuid.UUID(user_id), uuid.UUID(kb_id),
        )
    )
    base = datetime.now(timezone.utc) - timedelta(hours=1)
    for i, (q, a) in enumerate(turns):
        t_user = base + timedelta(seconds=i * 10)
        t_ai = t_user + timedelta(seconds=2)
        for role, content, ts in (("user", q, t_user), ("assistant", a, t_ai)):
            await pool.execute(
                "INSERT INTO conversation_message "
                "(conversation_id, role, content, created_at) "
                "VALUES ($1::uuid, $2, $3, $4)",
                conv_id, role, content, ts,
            )
    return conv_id


async def _turn_refs(
    client: httpx.AsyncClient, headers: dict, kb_id: str, session_id: str, turns: list[int]
) -> list[dict]:
    """按轮次序号从会话消息接口构造引用（seq = 选中消息的全局顺序）。"""
    msgs = (
        await client.get(f"/kb/{kb_id}/sessions/{session_id}/messages", headers=headers)
    ).json()
    selected: list[dict] = []
    for i in turns:
        selected += msgs[2 * i : 2 * i + 2]
    return [
        {"session_id": session_id, "msg_created_at": m["created_at"], "seq": n}
        for n, m in enumerate(selected)
    ]


async def _new_kb(client: httpx.AsyncClient, headers: dict, name: str) -> str:
    r = await client.post("/kb", headers=headers, json={"name": name, "language": "en"})
    assert r.status_code == 201, r.text
    return r.json()["id"]


async def test_excerpt_crud_flow(client, app_runtime, owner):
    """POST 回读整合 → 列表分页 → 详情 → 改名 → PATCH content 422 → 删除 404。"""
    _app, pool = app_runtime
    H = owner["headers"]
    kb_id = await _new_kb(client, H, "摘录测试库")
    session_id = await _seed_session(
        pool, owner["tenant_id"], owner["user_id"], kb_id,
        [("问题一：什么是摘录？", "摘录是独立存储的 Markdown 快照。"),
         ("问题二", "回答二"),
         ("问题三", "回答三")],
    )
    base = f"/kb/{kb_id}/excerpts"

    # 创建：只传引用，不传内容（服务端回读防篡改）
    r = await client.post(base, headers=H, json={
        "messages": await _turn_refs(client, H, kb_id, session_id, [0, 1]),
    })
    assert r.status_code == 201, r.text
    ex = r.json()
    assert "问题一" in ex["content"] and "Markdown 快照" in ex["content"]
    assert "问题二" in ex["content"] and "## 用户" in ex["content"] and "## 助手" in ex["content"]
    assert ex["title"].startswith("收藏 ·")  # 缺省标题自动生成
    assert ex["source_session_id"] == session_id
    assert len(ex["source_msg_refs"]) == 4
    ex_id = ex["id"]

    # 列表分页：再建两条，page_size=2 → total 3，首页 2 条且按更新时间倒序
    for _ in range(2):
        r = await client.post(base, headers=H, json={
            "messages": await _turn_refs(client, H, kb_id, session_id, [2]),
        })
        assert r.status_code == 201, r.text
    r = await client.get(base, headers=H, params={"page": 1, "page_size": 2})
    body = r.json()
    assert body["total"] == 3 and len(body["items"]) == 2
    assert all("content" not in item for item in body["items"])  # 列表不带正文

    # 详情（带正文）→ 改名 → 改名后详情生效
    r = await client.get(f"{base}/{ex_id}", headers=H)
    assert r.status_code == 200 and r.json()["content"] == ex["content"]
    r = await client.patch(f"{base}/{ex_id}", headers=H, json={"title": "我的收藏"})
    assert r.status_code == 200 and r.json()["title"] == "我的收藏"
    r = await client.get(f"{base}/{ex_id}", headers=H)
    assert r.json()["title"] == "我的收藏"

    # PATCH 含 content → 422（快照语义，模型层收紧）
    r = await client.patch(f"{base}/{ex_id}", headers=H,
                           json={"title": "x", "content": "篡改"})
    assert r.status_code == 422

    # 删除 → 详情 404
    assert (await client.delete(f"{base}/{ex_id}", headers=H)).status_code == 204
    assert (await client.get(f"{base}/{ex_id}", headers=H)).status_code == 404


async def test_excerpt_cross_user_404(client, app_runtime, owner):
    """同租户第二人访问他人摘录 → 404（个人资产 user_id 隔离，不暴露存在性）。"""
    _app, pool = app_runtime
    H = owner["headers"]
    kb_id = await _new_kb(client, H, "摘录隔离库")
    session_id = await _seed_session(
        pool, owner["tenant_id"], owner["user_id"], kb_id, [("问", "答")]
    )
    r = await client.post(f"/kb/{kb_id}/excerpts", headers=H, json={
        "messages": await _turn_refs(client, H, kb_id, session_id, [0]),
    })
    ex_id = r.json()["id"]

    # 第二个用户搬进同一租户（隐式租户模型下注册各自建租户，需手动合并）
    peer_name = f"x_{uuid.uuid4().hex[:10]}"
    peer_email = f"{peer_name}@example.org"
    await request_email_code(client, peer_email)
    r = await client.post("/auth/register",
                          json={"email": peer_email, "code": TEST_CODE,
                                "username": peer_name, "password": "passw0rd123"})
    assert r.status_code == 201, r.text
    peer_token = r.json()["access_token"]
    peer_id = (await pool.fetchrow('SELECT id FROM "user" WHERE email=$1', peer_email))["id"]
    await pool.execute('UPDATE "user" SET tenant_id=$1 WHERE id=$2',
                       owner["tenant_id"], peer_id)
    PH = {"Authorization": f"Bearer {peer_token}"}

    # 同租户、非本人：读/改/删全部 404
    base = f"/kb/{kb_id}/excerpts/{ex_id}"
    assert (await client.get(base, headers=PH)).status_code == 404
    assert (await client.patch(base, headers=PH, json={"title": "抢走"})).status_code == 404
    assert (await client.delete(base, headers=PH)).status_code == 404
    # 本人列表也不给别人的摘录
    r = await client.get(f"/kb/{kb_id}/excerpts", headers=PH)
    assert r.json()["total"] == 0


async def test_excerpt_boundaries(client, app_runtime, owner):
    """0 轮 422 / 引用落空 400 / 内容超 100KB 400 / 收藏数 100 上限 400。"""
    _app, pool = app_runtime
    H = owner["headers"]
    kb_id = await _new_kb(client, H, "摘录边界库")
    session_id = await _seed_session(
        pool, owner["tenant_id"], owner["user_id"], kb_id,
        [("问", "答" * 60000)],
    )  # 助手回答 ~120KB
    base = f"/kb/{kb_id}/excerpts"

    # 0 轮选中 → 422（至少勾选 1 轮）
    r = await client.post(base, headers=H, json={"messages": []})
    assert r.status_code == 422

    # 引用落空（时间戳对不上任何消息）→ 400，防脏快照
    r = await client.post(base, headers=H, json={"messages": [
        {"session_id": session_id, "msg_created_at": "2099-01-01T00:00:00Z", "seq": 0},
    ]})
    assert r.status_code == 400

    # 单条内容 > 100KB → 400 提示拆分
    r = await client.post(base, headers=H, json={
        "messages": await _turn_refs(client, H, kb_id, session_id, [0]),
    })
    assert r.status_code == 400 and "拆分" in r.json()["message"]

    # 收藏数量软上限（100 条/用户）→ 400 提示清理；批量播种 100 条
    await pool.execute(
        "INSERT INTO excerpt (tenant_id, user_id, kb_id, title, content) "
        "SELECT $1, $2, $3, '占位' || g, 'x' FROM generate_series(1, 100) g",
        owner["tenant_id"], owner["user_id"], uuid.UUID(kb_id),
    )
    sid2 = await _seed_session(pool, owner["tenant_id"], owner["user_id"], kb_id, [("问2", "答2")])
    r = await client.post(base, headers=H, json={
        "messages": await _turn_refs(client, H, kb_id, sid2, [0]),
    })
    assert r.status_code == 400 and "上限" in r.json()["message"]
