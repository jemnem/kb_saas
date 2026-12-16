"""文档显示名/描述（doc_meta）集成测试。

成本设计：不烧 LLM——用 apipeline_enqueue_documents 只写引擎状态行
（入队本身零 LLM 调用），够 PATCH 的"引擎内存在性校验"用；
后台流水线不驱动，纯业务库读写无引擎副作用。
"""

from __future__ import annotations

import uuid

import httpx
import pytest
from lightrag.utils import compute_mdhash_id

PASSWORD = "passw0rd123"


async def _register(client: httpx.AsyncClient) -> dict:
    from tests.conftest import TEST_CODE, request_email_code

    name = f"m_{uuid.uuid4().hex[:10]}"
    email = f"{name}@example.org"
    await request_email_code(client, email)
    r = await client.post(
        "/auth/register",
        json={"email": email, "code": TEST_CODE, "username": name, "password": PASSWORD},
    )
    assert r.status_code == 201, r.text
    return {"headers": {"Authorization": f"Bearer {r.json()['access_token']}"}}


async def _new_kb(client: httpx.AsyncClient, headers: dict) -> str:
    r = await client.post("/kb", headers=headers, json={"name": f"meta-{uuid.uuid4().hex[:6]}", "language": "en"})
    assert r.status_code == 201, r.text
    return r.json()["id"]


async def _seed_engine_doc(app_runtime, workspace: str, filename: str) -> str:
    """只入队状态行（写 LIGHTRAG_DOC_STATUS），不驱动后台流水线 → 零 LLM。"""
    _app, _pool = app_runtime
    rag = await _app.state.registry.get(workspace)
    await rag.apipeline_enqueue_documents(input=["占位内容"], file_paths=[filename])
    return compute_mdhash_id(filename, prefix="doc-")


async def _workspace_of(app_runtime, kb_id: str) -> str:
    _app, pool = app_runtime
    row = await pool.fetchrow("SELECT workspace FROM kb WHERE id=$1", uuid.UUID(kb_id))
    assert row is not None
    return row["workspace"]


@pytest.mark.asyncio
async def test_patch_meta_full_cycle(client, app_runtime, owner):
    """改名/描述 → 列表合并展示 → 清除回落 → 空补丁保持现值。"""
    H = owner["headers"]
    kb_id = await _new_kb(client, H)
    ws = await _workspace_of(app_runtime, kb_id)
    doc_id = await _seed_engine_doc(app_runtime, ws, "meta-doc-a.md")

    # 1. 设置显示名 + 描述
    r = await client.patch(
        f"/kb/{kb_id}/documents/{doc_id}/meta",
        headers=H,
        json={"display_name": "限流与配额机制说明", "description": "内部资料，勿外传"},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["id"] == doc_id
    assert body["display_name"] == "限流与配额机制说明"
    assert body["description"] == "内部资料，勿外传"

    # 2. 列表合并展示 meta
    r = await client.get(f"/kb/{kb_id}/documents", headers=H)
    assert r.status_code == 200
    item = next(d for d in r.json() if d["id"] == doc_id)
    assert item["display_name"] == "限流与配额机制说明"
    assert item["description"] == "内部资料，勿外传"
    assert item["file_path"] == "meta-doc-a.md"  # 引擎事实源不动

    # 3. 清除显示名（null）→ 回落原文件名；描述保留
    r = await client.patch(
        f"/kb/{kb_id}/documents/{doc_id}/meta", headers=H, json={"display_name": None}
    )
    assert r.status_code == 200
    assert r.json()["display_name"] is None
    assert r.json()["description"] == "内部资料，勿外传"
    item = next(d for d in (await client.get(f"/kb/{kb_id}/documents", headers=H)).json() if d["id"] == doc_id)
    assert item["display_name"] is None

    # 4. 空补丁（无字段）= 不变更
    r = await client.patch(f"/kb/{kb_id}/documents/{doc_id}/meta", headers=H, json={})
    assert r.status_code == 200
    assert r.json()["display_name"] is None
    assert r.json()["description"] == "内部资料，勿外传"


@pytest.mark.asyncio
async def test_patch_meta_unknown_doc_404(client, owner):
    """引擎里不存在的 doc_id → 404（404 与越权不可区分，与摘录同款语义）。"""
    r = await client.patch(
        f"/kb/{uuid.uuid4()}/documents/doc-{uuid.uuid4().hex[:8]}/meta",
        headers=owner["headers"],
        json={"display_name": "x"},
    )
    assert r.status_code == 404


@pytest.mark.asyncio
async def test_patch_meta_validation(client, app_runtime, owner):
    """超长 400 / 未知字段 422 / 空白串等价清除。"""
    H = owner["headers"]
    kb_id = await _new_kb(client, H)
    ws = await _workspace_of(app_runtime, kb_id)
    doc_id = await _seed_engine_doc(app_runtime, ws, "meta-doc-b.md")
    url = f"/kb/{kb_id}/documents/{doc_id}/meta"

    r = await client.patch(url, headers=H, json={"display_name": "x" * 201})
    assert r.status_code == 400
    r = await client.patch(url, headers=H, json={"description": "y" * 501})
    assert r.status_code == 400
    r = await client.patch(url, headers=H, json={"display_name": "ok", "hacker": 1})
    assert r.status_code == 422

    # 空白串 = 清除
    r = await client.patch(url, headers=H, json={"display_name": "  ", "description": ""})
    assert r.status_code == 200
    assert r.json()["display_name"] is None and r.json()["description"] is None


@pytest.mark.asyncio
async def test_patch_meta_cross_tenant_403(client, owner):
    """跨租户访问他人 kb 的文档 meta → 403（tenant_workspace 防线）。"""
    other = await _register(client)
    kb_id = await _new_kb(client, owner["headers"])
    r = await client.patch(
        f"/kb/{kb_id}/documents/doc-{uuid.uuid4().hex[:8]}/meta",
        headers=other["headers"],
        json={"display_name": "偷改"},
    )
    assert r.status_code == 403


@pytest.mark.asyncio
async def test_delete_clears_meta(client, app_runtime, owner):
    """删除文档 → doc_meta 同步清理；列表不再带 meta（引擎行也没了）。"""
    H = owner["headers"]
    kb_id = await _new_kb(client, H)
    ws = await _workspace_of(app_runtime, kb_id)
    doc_id = await _seed_engine_doc(app_runtime, ws, "meta-doc-c.md")

    r = await client.patch(
        f"/kb/{kb_id}/documents/{doc_id}/meta", headers=H, json={"display_name": "待删"}
    )
    assert r.status_code == 200

    r = await client.delete(f"/kb/{kb_id}/documents/{doc_id}", headers=H)
    assert r.status_code == 204
    _app, pool = app_runtime
    n = await pool.fetchval("SELECT count(*) FROM doc_meta WHERE kb_id=$1", uuid.UUID(kb_id))
    assert n == 0
