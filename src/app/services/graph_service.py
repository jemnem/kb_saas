"""图谱服务（MVP3 功能二）：只读三接口的业务逻辑。

事实源分工：图数据全部来自引擎图存储（lightrag_graph_nodes/edges），本层
只做"引擎返回 → 统一契约"的序列化与截断语义整理，不缓存、不改数据。

引擎事实（LightRAG 1.5.8 实测）：
- get_knowledge_graph(node_label, max_depth, max_nodes)：label="*" 时按真实
  关联度（degree）倒序取前 N 个节点（SQL 聚合），label=实体名时从种子 BFS
  展开；节点/边都是 KnowledgeGraphNode/Edge 对象，业务字段在 .properties；
- 边没有 type 字段，关系类型 = properties.keywords；实体类型 = properties.entity_type；
- search_labels 在图存储对象上（rag.chunk_entity_relation_graph），服务端打分
  排序（精确 > 前缀 > 包含），空查询返回空列表；
- total_nodes/total_edges 用按 workspace 过滤的计数 SQL（不拉全图数一遍），
  namespace 从存储实例读取（当前为 chunk_entity_relation，不写死）。

只读、不调用大模型、不计配额。
"""

from __future__ import annotations

from typing import Any

from lightrag import LightRAG

_GRAPH_NAMESPACE = "chunk_entity_relation"


def _field(obj: Any, key: str, default: Any = None) -> Any:
    """引擎返回既有 dict 也有对象（踩坑位）：统一按属性名兼容取值。"""
    if obj is None:
        return default
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)


def _props(obj: Any) -> dict[str, Any]:
    return _field(obj, "properties", {}) or {}


def serialize_nodes(nodes: list) -> list[dict]:
    out: list[dict] = []
    for n in nodes:
        p = _props(n)
        out.append(
            {
                "id": _field(n, "id"),
                "entity_type": p.get("entity_type") or "unknown",
                "description": p.get("description") or "",
                "file_path": p.get("file_path") or "",
            }
        )
    return out


def serialize_edges(edges: list) -> list[dict]:
    out: list[dict] = []
    for e in edges:
        p = _props(e)
        out.append(
            {
                "src": _field(e, "source"),
                "tgt": _field(e, "target"),
                "keywords": p.get("keywords") or "",
                "description": p.get("description") or "",
                "weight": p.get("weight"),
                "file_path": p.get("file_path") or "",
            }
        )
    return out


async def _degree_map(pool, workspace: str, namespace: str, node_ids: list[str]) -> dict[str, int]:
    """一次 SQL 求这批节点的真实关联度（引擎 wildcard 排序口径同款）。"""
    if not node_ids:
        return {}
    rows = await pool.fetch(
        """
        SELECT id, COUNT(*) AS degree
        FROM (
            SELECT src_id AS id FROM lightrag_graph_edges
            WHERE workspace = $1 AND namespace = $2
              AND src_id = ANY($3::text[])
            UNION ALL
            SELECT tgt_id AS id FROM lightrag_graph_edges
            WHERE workspace = $1 AND namespace = $2
              AND tgt_id = ANY($3::text[])
        ) sub
        GROUP BY id
        """,
        workspace,
        namespace,
        node_ids,
    )
    return {r["id"]: int(r["degree"]) for r in rows}


async def count_totals(pool, workspace: str, namespace: str = _GRAPH_NAMESPACE) -> tuple[int, int]:
    nodes = await pool.fetchval(
        "SELECT count(*) FROM lightrag_graph_nodes WHERE workspace = $1 AND namespace = $2",
        workspace,
        namespace,
    )
    edges = await pool.fetchval(
        "SELECT count(*) FROM lightrag_graph_edges WHERE workspace = $1 AND namespace = $2",
        workspace,
        namespace,
    )
    return int(nodes or 0), int(edges or 0)


async def overview(rag: LightRAG, pool, workspace: str, limit: int) -> dict:
    """总览：按真实关联度倒序取前 N 个实体及其之间的边（引擎 wildcard 口径）。"""
    kg = await rag.get_knowledge_graph("*", max_depth=1, max_nodes=limit)
    nodes = serialize_nodes(_field(kg, "nodes", []))
    edges = serialize_edges(_field(kg, "edges", []))
    namespace = getattr(rag.chunk_entity_relation_graph, "namespace", _GRAPH_NAMESPACE)
    degrees = await _degree_map(
        pool, workspace, namespace, [n["id"] for n in nodes]
    )
    for n in nodes:
        n["degree"] = degrees.get(n["id"], 0)
    total_nodes, total_edges = await count_totals(pool, workspace, namespace)
    return {
        "nodes": nodes,
        "edges": edges,
        "total_nodes": total_nodes,
        "total_edges": total_edges,
        "is_truncated": bool(_field(kg, "is_truncated", False)) or total_nodes > len(nodes),
    }


async def expand(rag: LightRAG, pool, workspace: str, label: str, depth: int, limit: int) -> dict:
    """展开某实体的邻居子图（种子 BFS，1~2 层）。实体名按原文精确匹配。"""
    kg = await rag.get_knowledge_graph(label, max_depth=depth, max_nodes=limit)
    nodes = serialize_nodes(_field(kg, "nodes", []))
    edges = serialize_edges(_field(kg, "edges", []))
    namespace = getattr(rag.chunk_entity_relation_graph, "namespace", _GRAPH_NAMESPACE)
    degrees = await _degree_map(pool, workspace, namespace, [n["id"] for n in nodes])
    for n in nodes:
        n["degree"] = degrees.get(n["id"], 0)
    total_nodes, total_edges = await count_totals(pool, workspace, namespace)
    return {
        "nodes": nodes,
        "edges": edges,
        "total_nodes": total_nodes,
        "total_edges": total_edges,
        "is_truncated": bool(_field(kg, "is_truncated", False)),
    }


async def search(rag: LightRAG, q: str, limit: int) -> list[str]:
    """实体名称模糊搜索（引擎服务端打分：精确 > 前缀 > 包含）。只返回名称列表。"""
    return list(await rag.chunk_entity_relation_graph.search_labels(q, limit=limit))
