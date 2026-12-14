# Stage 2 — 知识图谱后端：三个只读接口

> 拆自《MVP3功能设计方案.md》§2.2~§2.3。决策依据：D3（总览默认 50 实体）。

### 阶段目标
新增图谱只读接口：总览 / 展开 / 搜索。不调用大模型、不计配额，权限沿用 `tenant_workspace`。

### 前置知识
- 引擎图存储 API：`rag.get_knowledge_graph(node_label, max_depth, max_nodes)`（label 传 `"*"` 取全图概览），`rag.search_labels(q, ...)`（精确 > 前缀 > 包含）；实现在 `lightrag/kg/pgtable_impl.py`；
- 引擎返回值**既有 dict 也有对象**（上轮踩坑）：读取统一走兼容取值函数；
- 边没有 type 字段，用 `keywords` 当关系类型；实体类型 44 种且随数据变化，颜色分配是前端的事，后端只透传 `entity_type`。

### 🔧 具体任务
1. **新建 `src/app/services/graph_service.py`**：
   - `overview(rag, limit)`：`get_knowledge_graph("*", ...)` 截取关联度（degree）最高的 N 个实体及其间的边；
   - `expand(rag, label, depth, limit)`：指定实体的 1~2 层邻居子图；
   - `search(rag, q, limit)`：`search_labels` 只返回名称列表；
   - `count_totals(rag 或 pool, workspace)`：total_nodes/total_edges 一条按 workspace 过滤的计数 SQL；
   - 统一序列化：`nodes[{id,entity_type,description,file_path,degree}]`、`edges[{src,tgt,keywords,description,weight,file_path}]`、`total_nodes`、`total_edges`、`is_truncated`；
2. **新建 `src/app/routers/graph.py`**（prefix `/kb`）：
   | 方法 | 路径 | 参数 |
   |---|---|---|
   | GET | `/kb/{kb_id}/graph/overview` | `limit`（默认 50，范围 20–1000） |
   | GET | `/kb/{kb_id}/graph/expand` | `label`（查询参数，不放路径）、`depth`(1|2)、`limit`（默认 100） |
   | GET | `/kb/{kb_id}/graph/search` | `q`、`limit`（默认 20） |
3. **main.py 注册路由**；registry.busy 保护（图查询是引擎长操作，与问答同款不标 busy 会被淘汰回收）。

### 边界场景
| 场景 | 处理 |
|---|---|
| 知识库为空 | 返回空数组（total 0），前端显示空态 |
| 换过 embedding 模型的旧库 | 实例创建失败，沿用现有明确报错 |
| 实体名含 `/` `#` 等字符 | 走查询参数 |
| limit 越界 | 422（FastAPI 校验） |

### 需要实现的文件
`src/app/services/graph_service.py`（新）、`src/app/routers/graph.py`（新）、`src/app/main.py`（注册）、`tests/integration/test_graph.py`。

### ✅ 验证方式
pytest 集成测试（mock 或真实引擎：三接口形状、limit 校验 422、空库空数组、搜索命中）；手工对主库 2773 实体的 KB 跑 overview 确认 total 与截断标记。

### 常见坑
- **实体名放路径**：名称含 `/` 会撞路由匹配，必须查询参数；
- **引擎 dict/object 双形态**：别直接 `node["id"]`，兼容取值；
- **total 计数别拉全图再数**：用 SQL count。
