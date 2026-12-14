# Stage 4 — 回答溯源后端：两段式查询 + citations 快照

> 拆自《MVP3功能设计方案.md》§3.1~§3.4、§3.7；蓝本《docs/待解决问题.md》附录 A + git 历史 841f8a4。曾有完整实现（2026-12-12 回退），本阶段按已验证路径重建。

### 阶段目标
回答携带"依据了哪些材料"：原文片段（chunk）/实体/关系。两段式检索→生成，不多调用大模型；SSE 推送 `citations` 事件；材料快照与回答正文同批落库；历史消息回放携带 citations。

### 前置知识（上轮踩过的坑，必读）
| 坑 | 对策 |
|---|---|
| 路由调的是服务层包装 | 改 save_message 签名时服务层与仓储层同步 |
| asyncpg 读 JSONB 得到 str | 历史接口返回前 json.loads |
| 关键词预置漏了不报错、只是多一次 LLM 调用 | 集成测试断言 keywords 已预置 |
| 引擎返回 dict/object 双形态 | 统一兼容取值函数 |

### 引擎事实（附录 A 沉淀）
- `rag.aquery_data(query, param)`：只检索不生成，返回 chunks/entities/relationships/keywords；
- 第二段 `rag.aquery(query, param)` 时把第一段的 keywords 写进 QueryParam（`param.keywords` / hl_keywords 路径按引擎版本实测），引擎跳过关键词抽取——**零额外 LLM 成本**；
- 两段用同一组 QueryParam（mode/top_k/chunk_top_k/预算）。

### 🔧 具体任务
1. **migration 010_citations.sql**：`ALTER TABLE conversation_message ADD COLUMN IF NOT EXISTS citations JSONB`（可空，仅 AI 回复携带）；
2. **repos/conversation_repo.py**：`save_message` 加 citations 参数（写 `json.dumps`）；`list_messages` 读列（读回 str 由调用方解析或仓储统一解析）；
3. **services/query_service.py**：
   - `retrieve_citations(rag, query, opts)`：aquery_data → 整理 `{chunks:[{chunk_id,file_path,headings,snippet≤600}], entities:[{entity_name,entity_type,description≤400,source_id}], relationships:[{src,tgt,keywords,description≤400,source_id}]}`（source_id 为本次补充项：entities/relationships 从返回中提取 chunk 引用）；
   - `stream_answer_with_citations`：先 retrieve（拿 citations + keywords），再带 keywords aquery 流式生成（registry.busy 生命周期覆盖两段）；
   - `save_message` 透传 citations；
4. **routers/query.py**：
   - 事件时序：`meta` → 保存用户消息 → `citations`（检索材料）→ `token`×N → 保存回答+citations → `done`；
   - 三处保存（正常结束 / CancelledError+GeneratorExit / Exception）都带 citations 快照——**与正文同一次保存**；
   - bypass 直答：不检索、无 citations 事件、落库 citations=NULL；
   - 历史消息接口返回的每条 AI 回复加 `citations` 字段（JSONB 解析后）。

### 边界场景
| 场景 | 处理 |
|---|---|
| bypass 直答 / query 缓存命中 | 无 citations（NULL），前端无入口不报错 |
| 快速回答模式（naive，纯向量） | citations 只有 chunks，entities/relationships 为空数组 |
| 客户端断开 | 已产出正文 + citations 快照照常落库 |
| aquery_data 抛错 | 整条流 error 事件（与现有错误路径一致） |

### 需要实现的文件
`migrations/010_citations.sql`、`src/app/repos/conversation_repo.py`、`src/app/services/query_service.py`、`src/app/routers/query.py`、`tests/integration/`（citations 断言 + keywords 预置断言）。

### ✅ 验证方式
pytest 集成测试：SSE 事件序列含 citations 且在首个 token 前、三处落库都带快照、历史回放 citations 一致、bypass 无 citations、keywords 预置断言（不触发二次抽取）；实测首 token 延迟增幅（预期 1–2s，两次检索代价）。

### 常见坑
- **快照与正文分两次保存**：会出现"正文有了依据没有"，必须同一行同批写；
- **事件顺序**：citations 必须在 meta 之后 token 之前，前端靠它先渲染骨架；
- **第一段检索忘了进 registry.busy**：长操作被空闲淘汰打断；
- **aquery_data 的返回结构按引擎 1.5.8 实测为准**，别照抄旧文档。
