/** 图谱接口（MVP3 功能二，对应 src/app/routers/graph.py 三个只读接口） */

import { request } from './client'

/** 图谱节点（实体）。id 即实体名（LightRAG 图存储以实体名为主键）。 */
export interface GraphNode {
  id: string
  entity_type: string
  description: string
  file_path: string
  degree: number
}

/** 图谱边（关系）。关系类型 = keywords，引擎无独立 type 字段。 */
export interface GraphEdge {
  src: string
  tgt: string
  keywords: string
  description: string
  weight: number | null
  file_path: string
}

/** overview / expand 共用返回结构 */
export interface GraphData {
  nodes: GraphNode[]
  edges: GraphEdge[]
  total_nodes: number
  total_edges: number
  is_truncated: boolean
}

export const graphApi = {
  /** 总览：按关联度倒序取前 limit 个实体及其之间的边 */
  overview: (kbId: string, limit = 50) =>
    request<GraphData>(`/kb/${kbId}/graph/overview?limit=${limit}`),

  /** 展开某实体的邻居子图（实体名可能含 / # 等字符，必须走查询参数；层级 1~3 可调） */
  expand: (kbId: string, label: string, depth: 1 | 2 | 3, limit = 100) =>
    request<GraphData>(
      `/kb/${kbId}/graph/expand?label=${encodeURIComponent(label)}&depth=${depth}&limit=${limit}`,
    ),

  /** 实体名称模糊搜索，只返回名称列表（服务端打分：精确 > 前缀 > 包含） */
  search: (kbId: string, q: string, limit = 20) =>
    request<{ labels: string[] }>(
      `/kb/${kbId}/graph/search?q=${encodeURIComponent(q)}&limit=${limit}`,
    ),
}
