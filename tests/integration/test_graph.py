"""MVP3 功能二（知识图谱）集成测试：三接口契约 + 边界 + 序列化。

不调 LLM。空库/参数校验走真实引擎实例（空 workspace 不触发模型调用）；
播种数据场景直接测 graph_service 序列化层（FakeRAG）——引擎有"图非空但
向量存储为空拒绝启动"的基线门禁，只播图数据会触发 VectorStorageEmptyError，
而造假向量存储的成本远高于对服务层直测（序列化/degree/计数 SQL 都是本层职责）。
"""

from __future__ import annotations

import json

import httpx
from lightrag.types import KnowledgeGraph, KnowledgeGraphEdge, KnowledgeGraphNode


async def _new_kb(client: httpx.AsyncClient, headers: dict, name: str) -> str:
    r = await client.post("/kb", headers=headers, json={"name": name, "language": "en"})
    assert r.status_code == 201, r.json() if r.status_code != 201 else ""
    return r.json()["id"]


# ---------- FakeRAG：形态对齐引擎 1.5.8（对象返回 + storage 属性） ----------


class _FakeGraphStorage:
    namespace = "chunk_entity_relation"

    async def search_labels(self, q: str, limit: int = 50) -> list[str]:
        data = {"限": ["限流"], "配": ["配额", "限流"]}
        return data.get(q, [])[:limit]


class FakeRAG:
    """get_knowledge_graph 由构造时注入的 handler 决定返回。"""

    chunk_entity_relation_graph = _FakeGraphStorage()

    def __init__(self, handler):
        self._handler = handler

    async def get_knowledge_graph(self, node_label: str, max_depth: int = 3, max_nodes=None):
        result = self._handler(node_label, max_depth, max_nodes)
        if hasattr(result, "__await__"):
            return await result
        return result


def _node(nid: str, etype: str, desc: str, fp: str) -> KnowledgeGraphNode:
    return KnowledgeGraphNode(
        id=nid, labels=[nid],
        properties={"entity_id": nid, "entity_type": etype, "description": desc, "file_path": fp},
    )


def _edge(src: str, tgt: str, kw: str, desc: str, weight: float, fp: str) -> KnowledgeGraphEdge:
    return KnowledgeGraphEdge(
        id=f"{src}->{tgt}", type=None, source=src, target=tgt,
        properties={"keywords": kw, "description": desc, "weight": weight, "file_path": fp},
    )


_SEEDED = KnowledgeGraph(
    nodes=[
        _node("限流", "concept", "限制请求速率", "a.md"),
        _node("配额", "concept", "每日使用上限", "a.md"),
        _node("网关", "component", "请求入口", "b.md"),
    ],
    edges=[
        _edge("限流", "配额", "属于", "配额属于限流体系", 8.0, "a.md"),
        _edge("限流", "网关", "部署在", "限流在网关执行", 5.0, "b.md"),
    ],
    is_truncated=False,
)


# ---------- 空库与参数校验（真实引擎路径） ----------


async def test_graph_empty_kb(client, app_runtime, owner):
    """空知识库：三接口返回空结构，total 为 0（前端空态依据）。"""
    _app, _pool = app_runtime
    H = owner["headers"]
    kb_id = await _new_kb(client, H, "空图谱库")
    r = await client.get(f"/kb/{kb_id}/graph/overview", headers=H)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body == {
        "nodes": [], "edges": [], "total_nodes": 0, "total_edges": 0,
        "is_truncated": False,
    }
    r = await client.get(f"/kb/{kb_id}/graph/expand", headers=H,
                         params={"label": "限流"})
    assert r.status_code == 200 and r.json()["nodes"] == []
    r = await client.get(f"/kb/{kb_id}/graph/search", headers=H, params={"q": "限流"})
    assert r.status_code == 200 and r.json()["labels"] == []


async def test_graph_param_validation(client, app_runtime, owner):
    """limit/depth 越界 422（FastAPI 校验，入口层拦截）；未登录 401。"""
    _app, _pool = app_runtime
    H = owner["headers"]
    kb_id = await _new_kb(client, H, "图谱参数库")
    base = f"/kb/{kb_id}/graph"
    assert (await client.get(f"{base}/overview", headers=H,
                             params={"limit": 0})).status_code == 422
    assert (await client.get(f"{base}/overview", headers=H,
                             params={"limit": 1001})).status_code == 422
    assert (await client.get(f"{base}/overview", headers=H,
                             params={"limit": 10})).status_code == 200  # 默认口径 Top 10
    assert (await client.get(f"{base}/expand", headers=H,
                             params={"label": "x", "depth": 3})).status_code == 200
    assert (await client.get(f"{base}/expand", headers=H,
                             params={"label": "x", "depth": 4})).status_code == 422
    assert (await client.get(f"{base}/expand", headers=H,
                             params={"label": "x", "limit": 0})).status_code == 422
    assert (await client.get(f"{base}/search", headers=H,
                             params={"q": ""})).status_code == 422
    assert (await client.get(f"{base}/overview")).status_code == 401


# ---------- 序列化与统计（graph_service 直测，FakeRAG） ----------


async def test_graph_overview_serialization(app_runtime, owner, client):
    """总览：节点/边统一契约形状 + degree + total + 截断标记。"""
    _app, pool = app_runtime
    kb_id = await _new_kb(client, owner["headers"], "图谱总览库")
    ws = await pool.fetchval("SELECT workspace FROM kb WHERE id=$1::uuid", kb_id)
    # 播种引擎表：degree/计数 SQL 走真实数据
    ns = "chunk_entity_relation"
    for nid, etype, fp in (("限流", "concept", "a.md"), ("配额", "concept", "a.md"),
                           ("网关", "component", "b.md")):
        await pool.execute(
            "INSERT INTO lightrag_graph_nodes (workspace, namespace, id, properties) "
            "VALUES ($1, $2, $3, $4::jsonb)",
            ws, ns, nid, json.dumps({"entity_id": nid, "entity_type": etype, "file_path": fp}, ensure_ascii=False),
        )
    for src, tgt in (("限流", "配额"), ("限流", "网关")):
        await pool.execute(
            "INSERT INTO lightrag_graph_edges (workspace, namespace, src_id, tgt_id, properties) "
            "VALUES ($1, $2, $3, $4, $5::jsonb)",
            ws, ns, src, tgt, json.dumps({"keywords": "属于"}, ensure_ascii=False),
        )

    from app.services import graph_service

    rag = FakeRAG(lambda label, depth, max_nodes: _SEEDED)
    body = await graph_service.overview(rag, pool, ws, limit=50)
    assert body["total_nodes"] == 3 and body["total_edges"] == 2
    assert body["is_truncated"] is False
    node = next(n for n in body["nodes"] if n["id"] == "限流")
    assert node["file_path"] == "a.md"
    assert node["degree"] == 2  # 真实 degree 来自引擎表聚合，不是子图内度数
    assert node["branch_weight"] >= 2 and node["chain_depth"] in (0, 1, 2)  # 复合权重字段在位
    edge = next(e for e in body["edges"] if e["src"] == "限流" and e["tgt"] == "配额")
    assert edge["keywords"] == "属于" and edge["weight"] == 8.0


async def test_graph_overview_doc_mode(app_runtime, owner, client):
    """doc 模式：文档实体精确命中 + 跨文档一跳邻居作边界 + 跨文档边保留 + 统计字段。"""
    _app, pool = app_runtime
    kb_id = await _new_kb(client, owner["headers"], "图谱文档库")
    ws = await pool.fetchval("SELECT workspace FROM kb WHERE id=$1::uuid", kb_id)
    ns = "chunk_entity_relation"
    seeds = (("限流", "a.md"), ("配额", "a.md"), ("重试", "a.md"), ("网关", "b.md"), ("路由", "b.md"))
    for nid, fp in seeds:
        await pool.execute(
            "INSERT INTO lightrag_graph_nodes (workspace, namespace, id, properties) "
            "VALUES ($1, $2, $3, $4::jsonb)",
            ws, ns, nid,
            json.dumps({"entity_id": nid, "description": f"{nid} 描述", "file_path": fp}, ensure_ascii=False),
        )
    for src, tgt in (("限流", "配额"), ("限流", "重试"), ("限流", "网关"), ("网关", "路由")):
        await pool.execute(
            "INSERT INTO lightrag_graph_edges (workspace, namespace, src_id, tgt_id, properties) "
            "VALUES ($1, $2, $3, $4, $5::jsonb)",
            ws, ns, src, tgt, json.dumps({"keywords": "关联"}, ensure_ascii=False),
        )

    from app.services import graph_service

    rag = FakeRAG(lambda *a: None)  # doc 模式直查 SQL，不经过引擎
    body = await graph_service.overview(rag, pool, ws, 10, doc="a.md")
    ids = {n["id"] for n in body["nodes"]}
    by_id = {n["id"]: n for n in body["nodes"]}
    # 文档实体精确命中（b.md 的「路由」是二跳邻居，不进画面）
    assert {"限流", "配额", "重试"} <= ids and "路由" not in ids
    # 跨文档一跳邻居 → 边界节点标记
    assert "网关" in ids and by_id["网关"]["boundary"] is True
    assert by_id["限流"]["boundary"] is False
    # 跨文档边保留；边界实体自己的边（网关-路由）不保留
    ekeys = {(e["src"], e["tgt"]) for e in body["edges"]}
    assert ("限流", "网关") in ekeys and ("网关", "路由") not in ekeys
    # 统计字段：限流二跳可达 {配额,重试,网关,路由} = 4，链长经网关为 2
    assert by_id["限流"]["branch_weight"] == 4 and by_id["限流"]["chain_depth"] == 2
    assert body["is_truncated"] is True  # 全库 5 > 画面 4


async def test_graph_expand_stats_fields(app_runtime, owner, client):
    """expand：配额分流不变，节点带 branch_weight / chain_depth。"""
    _app, pool = app_runtime
    kb_id = await _new_kb(client, owner["headers"], "图谱展开统计库")
    ws = await pool.fetchval("SELECT workspace FROM kb WHERE id=$1::uuid", kb_id)

    from app.services import graph_service

    async def handler(label, depth, max_nodes):
        assert label == "限流" and depth == 1
        return _SEEDED

    body = await graph_service.expand(FakeRAG(handler), pool, ws, "限流", 1, 100)
    assert {n["id"] for n in body["nodes"]} == {"限流", "配额", "网关"}
    assert all("branch_weight" in n and "chain_depth" in n for n in body["nodes"])


async def test_graph_expand_serialization(app_runtime, owner, client):
    """展开：种子实体 + 邻居序列化；total 保持全库口径。"""
    _app, pool = app_runtime
    kb_id = await _new_kb(client, owner["headers"], "图谱展开库")
    ws = await pool.fetchval("SELECT workspace FROM kb WHERE id=$1::uuid", kb_id)

    from app.services import graph_service

    async def handler(label, depth, max_nodes):
        assert label == "限流" and depth == 1
        return _SEEDED

    body = await graph_service.expand(FakeRAG(handler), pool, ws, "限流", 1, 100)
    assert body["nodes"][0]["id"] == "限流"
    assert {n["id"] for n in body["nodes"]} == {"限流", "配额", "网关"}
    assert body["total_nodes"] == 0  # 未播种引擎表：total 是全库口径


async def test_graph_search_service(app_runtime):
    """搜索：透传图存储 search_labels，返回名称列表。"""
    from app.services import graph_service

    labels = await graph_service.search(FakeRAG(lambda *a: None), "限", 20)
    assert labels == ["限流"]
    labels = await graph_service.search(FakeRAG(lambda *a: None), "配", 1)
    assert labels == ["配额"]  # limit 截断生效
