"""图谱服务（MVP3 功能二）：只读三接口的业务逻辑。

事实源分工：图数据全部来自引擎图存储（lightrag_graph_nodes/edges），本层
只做"引擎返回 → 统一契约"的序列化与截断语义整理，不缓存、不改数据。

引擎事实（LightRAG 1.5.8 实测）：
- get_knowledge_graph(node_label, max_depth, max_nodes)：label="*" 时按真实
  关联度（degree）倒序取前 N 个节点（SQL 聚合），label=实体名时从种子 BFS
  展开；节点/边都是 KnowledgeGraphNode/Edge 对象，业务字段在 .properties；
- 边没有 type 字段，关系类型 = properties.keywords；
- search_labels 在图存储对象上（rag.chunk_entity_relation_graph），服务端打分
  排序（精确 > 前缀 > 包含），空查询返回空列表；
- total_nodes/total_edges 用按 workspace 过滤的计数 SQL（不拉全图数一遍），
  namespace 从存储实例读取（当前为 chunk_entity_relation，不写死）。

只读、不调用大模型、不计配额。
"""

from __future__ import annotations

import json
from collections import deque
from typing import Any

from lightrag import LightRAG

_GRAPH_NAMESPACE = "chunk_entity_relation"

# 走查反馈（2026-12-14）：展开 2 层以上时，每个一跳邻居最多贡献多少个后代节点。
# 目的：热点邻居（如挂 100 个子节点的大枢纽）不得吃光全局配额，把位置留给
# 信息量更均匀的其他分支；枢纽本身总是保留，用户想深入再点它（渐进披露）。
_NEIGHBOR_QUOTA = 8

# 展现规则定稿（2026-12-14）：总览先取候选池再按复合权重排序截取。
# 权重 = branch_weight（二跳内可达实体数，一跳邻居 ∪ 二跳可达，distinct、不含自身）；
# 链长 = chain_depth（每个一跳邻居若还有后继则 +1，取最大，上限 2）。
# 排序：branch_weight 倒序 → chain_depth 倒序 → degree 倒序 → id 兜底稳定。
_CANDIDATE_POOL = 200

# 按文档入口（2026-12-14 定稿）：doc 模式不走权重排序，直接 SQL 取该文档实体
# （上限 200，不过引擎——wildcard 按度数取会漏低度数节点）；一跳邻居里不属于
# 该文档的取复合权重前 limit 个作为边界节点（boundary=true，前端暗态渲染）。
_DOC_NODE_CAP = 200
_BOUNDARY_CAP = 60


def _field(obj: Any, key: str, default: Any = None) -> Any:
    """引擎返回既有 dict 也有对象（踩坑位）：统一按属性名兼容取值。"""
    if obj is None:
        return default
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)


def _props(obj: Any) -> dict[str, Any]:
    return _field(obj, "properties", {}) or {}


def _jsonb(v: Any) -> dict[str, Any]:
    """asyncpg 未配 json codec 时 jsonb 以 str 返回：统一解析成 dict。"""
    if v is None:
        return {}
    if isinstance(v, str):
        try:
            return json.loads(v)
        except ValueError:
            return {}
    return v


def serialize_nodes(nodes: list) -> list[dict]:
    out: list[dict] = []
    for n in nodes:
        p = _props(n)
        out.append(
            {
                "id": _field(n, "id"),
                "description": p.get("description") or "",
                "file_path": p.get("file_path") or "",
            }
        )
    return out


def _edge_from_row(r: Any) -> dict:
    """lightrag_graph_edges 行 → 统一契约（doc 模式 SQL 直取用）。"""
    p = _jsonb(r["properties"])
    return {
        "src": r["src_id"],
        "tgt": r["tgt_id"],
        "keywords": p.get("keywords") or "",
        "description": p.get("description") or "",
        "weight": p.get("weight"),
        "file_path": p.get("file_path") or "",
    }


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


async def _branch_stats(
    pool, workspace: str, namespace: str, node_ids: list[str]
) -> dict[str, tuple[int, int]]:
    """一次 SQL 求这批节点的复合权重与链长（展现规则定稿 2026-12-14）。

    - branch_weight：二跳内可达实体数 = 一跳邻居 ∪ 二跳可达（无向、distinct
      去重、不含自身）；edges 自连接两条得二跳可达；
    - chain_depth：二跳内最长链长——每个一跳邻居若还存在指向其他节点的边
      （排除回边与自环）则 +1，取最大值，上限 2；无邻居为 0。

    2026-12-15 性能改写：原 cd CTE 对每个一跳邻居行执行相关 EXISTS
    （src=nb OR tgt=nb 跨索引 OR 退化为对全边表逐行扫描，1 万边实测 ~1.4s）。
    现改为三次集合扫描（候选邻接 adj、邻居邻接 adj2、各自度数）+ 哈希连接，
    「nb 是否有指向别处的边」用 deg(nb) − edges(nid↔nb) > 0 判定，与 EXISTS
    语义等价：deg(nb) 已排除自环，减去 nb↔nid 之间的全部边后剩余即指向其他
    节点的边数。9907 边实测 1400ms → ~20ms。返回 {id: (branch_weight,
    chain_depth)}，不在结果里的节点为 (0, 0)。
    """
    if not node_ids:
        return {}
    rows = await pool.fetch(
        """
        WITH cand AS (
            SELECT unnest($3::text[]) AS id
        ),
        adj AS (
            SELECT e.src_id AS nid, e.tgt_id AS nb
            FROM lightrag_graph_edges e JOIN cand c ON e.src_id = c.id
            WHERE e.workspace = $1 AND e.namespace = $2 AND e.src_id <> e.tgt_id
            UNION ALL
            SELECT e.tgt_id AS nid, e.src_id AS nb
            FROM lightrag_graph_edges e JOIN cand c ON e.tgt_id = c.id
            WHERE e.workspace = $1 AND e.namespace = $2 AND e.src_id <> e.tgt_id
        ),
        nbs AS (
            SELECT DISTINCT nb FROM adj
        ),
        adj2 AS (
            SELECT e.src_id AS a, e.tgt_id AS b
            FROM lightrag_graph_edges e JOIN nbs n ON e.src_id = n.nb
            WHERE e.workspace = $1 AND e.namespace = $2 AND e.src_id <> e.tgt_id
            UNION ALL
            SELECT e.tgt_id AS a, e.src_id AS b
            FROM lightrag_graph_edges e JOIN nbs n ON e.tgt_id = n.nb
            WHERE e.workspace = $1 AND e.namespace = $2 AND e.src_id <> e.tgt_id
        ),
        hop2 AS (
            SELECT DISTINCT adj.nid AS nid, adj2.b AS to_id
            FROM adj JOIN adj2 ON adj2.a = adj.nb
            WHERE adj2.b <> adj.nid
        ),
        reach AS (
            SELECT nid, nb AS to_id FROM adj
            UNION
            SELECT nid, to_id FROM hop2
        ),
        bw AS (
            SELECT nid, count(*) AS v FROM reach GROUP BY nid
        ),
        nbdeg AS (
            SELECT a AS id, count(*) AS v FROM adj2 GROUP BY a
        ),
        pairdeg AS (
            SELECT nid, nb, count(*) AS v FROM adj GROUP BY nid, nb
        ),
        cd AS (
            SELECT pd.nid, max(CASE WHEN coalesce(nd.v, 0) - pd.v > 0 THEN 2 ELSE 1 END) AS v
            FROM pairdeg pd LEFT JOIN nbdeg nd ON nd.id = pd.nb
            GROUP BY pd.nid
        )
        SELECT cd.nid, coalesce(bw.v, 0) AS branch_weight, cd.v AS chain_depth
        FROM cd LEFT JOIN bw ON bw.nid = cd.nid
        """,
        workspace,
        namespace,
        node_ids,
    )
    return {r["nid"]: (int(r["branch_weight"]), int(r["chain_depth"])) for r in rows}


def _attach_stats(
    nodes: list[dict],
    degrees: dict[str, int],
    stats: dict[str, tuple[int, int]],
) -> None:
    """就地补 degree / branch_weight / chain_depth 三个统计字段。"""
    for n in nodes:
        n["degree"] = degrees.get(n["id"], 0)
        bw, cd = stats.get(n["id"], (0, 0))
        n["branch_weight"] = bw
        n["chain_depth"] = cd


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


async def overview(
    rag: LightRAG, pool, workspace: str, limit: int, doc: str | None = None
) -> dict:
    """总览。

    默认（权重模式）：先取候选池（引擎 wildcard，按度数前 _CANDIDATE_POOL 个，
    引擎同时返回候选间的边），对候选算 branch_weight / chain_depth 后按
    **branch_weight 倒序 → chain_depth 倒序 → degree 倒序** 截取前 limit 个，
    边只保留两端都在保留集内的。

    doc 模式（doc 参数给定）：SQL 按 file_path 精确匹配取该文档实体
    （上限 _DOC_NODE_CAP，不过引擎），按同一复合权重排序取前 limit 个；
    一跳邻居里不属于该文档的取复合权重前 limit 个作为边界节点（boundary=true）。
    """
    namespace = getattr(rag.chunk_entity_relation_graph, "namespace", _GRAPH_NAMESPACE)
    if doc:
        nodes, edges = await _overview_by_doc(pool, workspace, namespace, doc, limit)
    else:
        nodes, edges = await _overview_by_weight(rag, pool, workspace, namespace, limit)
    total_nodes, total_edges = await count_totals(pool, workspace, namespace)
    return {
        "nodes": nodes,
        "edges": edges,
        "total_nodes": total_nodes,
        "total_edges": total_edges,
        "is_truncated": total_nodes > len(nodes),
    }


async def _overview_by_weight(
    rag: LightRAG, pool, workspace: str, namespace: str, limit: int
) -> tuple[list[dict], list[dict]]:
    """权重模式总览：候选池 → 复合排序 → 截取 limit，边过滤到保留集。"""
    kg = await rag.get_knowledge_graph("*", max_depth=1, max_nodes=_CANDIDATE_POOL)
    nodes = serialize_nodes(_field(kg, "nodes", []))
    edges = serialize_edges(_field(kg, "edges", []))
    ids = [n["id"] for n in nodes]
    degrees = await _degree_map(pool, workspace, namespace, ids)
    stats = await _branch_stats(pool, workspace, namespace, ids)
    _attach_stats(nodes, degrees, stats)
    nodes.sort(key=lambda n: (-n["branch_weight"], -n["chain_depth"], -n["degree"], n["id"]))
    kept = nodes[:limit]
    keep_ids = {n["id"] for n in kept}
    return kept, [e for e in edges if e["src"] in keep_ids and e["tgt"] in keep_ids]


async def _overview_by_doc(
    pool, workspace: str, namespace: str, doc: str, limit: int
) -> tuple[list[dict], list[dict]]:
    """文档入口模式总览：文档实体按复合权重取前 limit 个 + 同量跨文档边界
    邻居 + 保留集内的全部关联边（2026-12-14 定稿：文档模式同样出 Top N，
    不整文档全量铺开）。"""
    rows = await pool.fetch(
        """
        SELECT id, properties FROM lightrag_graph_nodes
        WHERE workspace = $1 AND namespace = $2
          AND properties->>'file_path' = $3
        ORDER BY id
        LIMIT $4
        """,
        workspace,
        namespace,
        doc,
        _DOC_NODE_CAP,
    )
    doc_nodes: list[dict] = []
    doc_ids: list[str] = []
    for r in rows:
        p = _jsonb(r["properties"])
        doc_ids.append(r["id"])
        doc_nodes.append(
            {
                "id": r["id"],
                "description": p.get("description") or "",
                "file_path": p.get("file_path") or "",
                "boundary": False,
            }
        )
    if not doc_ids:
        return [], []
    # 文档实体的全部关联边（含指向其他文档邻居的跨文档边）
    edge_rows = await pool.fetch(
        """
        SELECT src_id, tgt_id, properties FROM lightrag_graph_edges
        WHERE workspace = $1 AND namespace = $2
          AND (src_id = ANY($3::text[]) OR tgt_id = ANY($3::text[]))
        """,
        workspace,
        namespace,
        doc_ids,
    )
    edges = [_edge_from_row(r) for r in edge_rows]
    # 一跳邻居中不属于该文档的：按度数取前 _BOUNDARY_CAP 个作为边界节点
    neighbor_pool = {e["src"] for e in edges} | {e["tgt"] for e in edges}
    neighbor_ids = sorted(neighbor_pool - set(doc_ids))
    degrees = await _degree_map(pool, workspace, namespace, doc_ids + neighbor_ids)
    boundary_ids = sorted(neighbor_ids, key=lambda x: (-degrees.get(x, 0), x))[:_BOUNDARY_CAP]
    boundary_nodes: list[dict] = []
    if boundary_ids:
        brows = await pool.fetch(
            """
            SELECT id, properties FROM lightrag_graph_nodes
            WHERE workspace = $1 AND namespace = $2 AND id = ANY($3::text[])
            """,
            workspace,
            namespace,
            boundary_ids,
        )
        for r in brows:
            p = _jsonb(r["properties"])
            boundary_nodes.append(
                {
                    "id": r["id"],
                    "description": p.get("description") or "",
                    "file_path": p.get("file_path") or "",
                    "boundary": True,
                }
            )
    all_nodes = doc_nodes + boundary_nodes
    stats = await _branch_stats(pool, workspace, namespace, [n["id"] for n in all_nodes])
    _attach_stats(all_nodes, degrees, stats)
    # 复合权重排序（与全库总览同口径）：branch_weight → chain_depth → degree
    rank = lambda n: (-n["branch_weight"], -n["chain_depth"], -n["degree"], n["id"])
    doc_nodes.sort(key=rank)
    boundary_nodes.sort(key=rank)
    doc_nodes = doc_nodes[:limit]
    boundary_nodes = boundary_nodes[:limit]
    all_nodes = doc_nodes + boundary_nodes
    keep_ids = {n["id"] for n in all_nodes}
    return all_nodes, [e for e in edges if e["src"] in keep_ids and e["tgt"] in keep_ids]


async def expand(rag: LightRAG, pool, workspace: str, label: str, depth: int, limit: int) -> dict:
    """展开某实体的邻居子图。

    depth 为 BFS 跳数（前端「N 层」含目标计数，故跳数 = N-1，引擎最小 1）。
    depth ≥ 2 时做**邻居配额分流**：按种子 BFS 归属每个一跳邻居的后代，
    每个邻居最多保留 _NEIGHBOR_QUOTA 个（按真实关联度倒序），其余连同
    其关联边丢弃并反映到 is_truncated——热点分支不挤占全局配额。
    实体名按原文精确匹配。
    """
    kg = await rag.get_knowledge_graph(label, max_depth=depth, max_nodes=limit)
    nodes = serialize_nodes(_field(kg, "nodes", []))
    edges = serialize_edges(_field(kg, "edges", []))

    # 邻居配额分流（depth ≥ 2）：归属后代 → 每个一跳邻居限量保留
    dropped = 0
    if depth >= 2 and nodes:
        seed = label
        ids = {n["id"] for n in nodes}
        if seed in ids:
            adj: dict[str, list[tuple[str, float]]] = {}
            for e in edges:
                s, t = e["src"], e["tgt"]
                if s in ids and t in ids:
                    w = float(e.get("weight") or 0)
                    adj.setdefault(s, []).append((t, w))
                    adj.setdefault(t, []).append((s, w))
            # BFS：记录每个节点的一跳祖先（via）与层数
            via = {seed: None}
            hop = {seed: 0}
            order: list[str] = []
            dq = deque([seed])
            while dq:
                cur = dq.popleft()
                order.append(cur)
                if hop[cur] >= depth:
                    continue
                for nxt, _w in sorted(adj.get(cur, []), key=lambda x: -x[1]):
                    if nxt not in via:
                        via[nxt] = nxt if hop[cur] == 0 else via[cur]  # 一跳邻居自成一分支
                        hop[nxt] = hop[cur] + 1
                        dq.append(nxt)
            degrees = {n["id"]: n.get("degree") or 0 for n in nodes}
            groups: dict[str, list[str]] = {}
            for nid in order:
                v = via.get(nid)
                if v is not None:
                    groups.setdefault(v, []).append(nid)
            keep: set[str] = {seed}
            for branch in groups.values():
                branch.sort(key=lambda x: -degrees.get(x, 0))
                keep.update(branch[:_NEIGHBOR_QUOTA])
            dropped = len([n for n in via if n not in keep])
            if dropped:
                nodes = [n for n in nodes if n["id"] in keep]
                edges = [e for e in edges if e["src"] in keep and e["tgt"] in keep]

    namespace = getattr(rag.chunk_entity_relation_graph, "namespace", _GRAPH_NAMESPACE)
    degrees = await _degree_map(pool, workspace, namespace, [n["id"] for n in nodes])
    stats = await _branch_stats(pool, workspace, namespace, [n["id"] for n in nodes])
    _attach_stats(nodes, degrees, stats)  # 排序配额逻辑不变，仅补充统计字段
    total_nodes, total_edges = await count_totals(pool, workspace, namespace)
    return {
        "nodes": nodes,
        "edges": edges,
        "total_nodes": total_nodes,
        "total_edges": total_edges,
        "is_truncated": bool(_field(kg, "is_truncated", False)) or dropped > 0,
    }


async def search(rag: LightRAG, q: str, limit: int) -> list[str]:
    """实体名称模糊搜索（引擎服务端打分：精确 > 前缀 > 包含）。只返回名称列表。"""
    return list(await rag.chunk_entity_relation_graph.search_labels(q, limit=limit))
