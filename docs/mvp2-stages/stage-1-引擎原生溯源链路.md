# Stage 1 — 引擎原生材料级溯源链路（D1：两段式查询 + citations 事件 + 落库快照）

> **状态（2026-12-12）：设计与验证记录保留，代码已回退**——溯源整体暂缓出 MVP2 范围（价值与交互未定，见 [mvp2待解决问题.md](mvp2待解决问题.md)）。本阶段曾实现于 commit 841f8a4 并通过 E2E（同日 rollback 回退了 query_service/query.py/conversation_repo/migration 007 的代码改动），实现路径与踩坑记录均已在下文验证，重启时按本文档重建即可，git 历史中 841f8a4 可作完整参考。

> 本文拆自《[MVP2功能设计方案-修正版.md](MVP2功能设计方案-修正版.md)》功能二（溯源收窄为引擎原生材料级后的现行设计）。本阶段为溯源主链的第一个实现阶段；上一阶段未过关不要进入本阶段。

### 阶段目标
在 [query_service.py](../../src/app/services/query_service.py) 落地**两段式查询**的材料级溯源后端：先 `aquery_data` 检索得 chunks/entities/relationships + keywords，再用同一组 keywords 预置 QueryParam 调 `aquery` 流式生成——引用展示块 = 答案依据块。后端把 `aquery_data` 结果组装为 citations 数据，SSE 新增 `citations` 事件下发，并随 assistant 消息落库 JSONB 快照。

### 前置知识
- **冒烟已验证事实（2026-12-12 实测，详见 git 历史 stage-1 冒烟实现记录）**：
  - **两段式 keywords 预置可行**：`QueryParam` 预置 `hl_keywords` 或 `ll_keywords` 非空即跳过关键词抽取 LLM（operate.py 已确认），第二次 `aquery` 零额外抽取成本；
  - **aquery_data 数组与最终渲染行序对齐校验通过**：chunks / entities / relationships 三块全 OK——我们持有的数组与进入 prompt 的最终 context 是同一份，引用与回答对齐由同一检索保证；
  - **aquery_data 返回 `metadata.keywords` 可直接复用**：high_level / low_level 取出即预置给第二次 aquery，无需自己拼装；
  - **引擎缓存命中返回 str 无引用**：没有检索过程也就没有 aquery_data，citations 置空走隐藏路径；
  - **`[n]` 文档级引用是引擎模板行为可保留**：正文里的引擎原生文档级编号照常渲染，与材料级 citations 面板并存不冲突。
- **引擎返回形态**：`aquery_data` 返回的 chunks / entities / relationships 既有 dict 也有对象，读取统一走 dict/getattr 兼容 helper。
- **句级标注方案已收窄**：段末编号标记 `[cN]` 标注 + 相似度回配兜底移入 Backlog（冒烟实测遵循率 77~90% 波动，精度与稳定性权衡后延后），本阶段不做任何生成文本解析与回配。

### citations 数据结构（SSE 事件 + 落库快照同构）
```jsonc
{
  "citations": {
    "chunks": [
      {"chunk_id": "doc-x-chunk-002", "file_path": "架构设计-限流与配额.md",
       "headings": "§2 API 限流", "snippet": "基于 PG 窗口表实现固定窗口计数…"}
    ],
    "entities": [
      {"entity_name": "rate_limit_window", "entity_type": "component",
       "description": "限流窗口表…", "source_id": "chunk-9f3a21"}
    ],
    "relationships": [
      {"src": "rate_limit_window", "tgt": "quota_service",
       "keywords": "协同防护", "description": "…"}
    ]
  }
}
```

### 🔧 具体任务
1. **两段式查询改造**：`stream_answer` 改为 `aquery_data`（mode=mix 检索）→ 取 `metadata.keywords` 预置 `QueryParam`（hl/ll_keywords）→ `aquery` 流式生成；
2. **citations 组装**：把 `aquery_data` 返回的 chunks / entities / relationships 按上述结构组装为 citations 数据（字段见结构定义，实体取 entity_name/type/description/source_id，关系取 src/tgt/keywords/description）；
3. **SSE 事件改造**：新增 `citations` 事件（meta 之后、token 之前发出），现有 `references` 文档级列表保留；
4. **落库**：assistant 消息附 citations 快照——`conversation_message` 加 `citations JSONB` 列（migration 007_citations.sql）——历史消息回放直接读快照，不重新检索；
5. **边界路径**：缓存命中（引擎返回 str）与 bypass 模式无检索过程 → citations 置空下发（或不下发事件），前端隐藏面板，不能报错。

### 需要实现的文件或模块
| 文件 | 职责 |
|---|---|
| `migrations/007_citations.sql` | conversation_message 加 citations JSONB 列 |
| `src/app/services/query_service.py` | 两段式查询、citations 组装、缓存命中/bypass 短路 |
| `src/app/routers/query.py` | SSE 新增 citations 事件 |
| `src/app/repos/conversation_repo.py` | citations 快照存取 |
| `tests/integration/` | 两段式检索 / citations 结构 / 边界路径 / 落库回放断言 |

### ✅ 验证方式
集成测试全绿 + 手工验证：提问后 SSE 流出现 citations 事件且内容与 `aquery_data` 返回一致；回答渲染正常（`[n]` 文档级引用保留）；缓存命中路径无 citations 不报错；bypass 模式无 citations 不报错；断开重进后历史消息回放快照正常。

### 常见坑
- **keywords 预置遗漏**：第二次 aquery 忘预置 hl/ll_keywords 不会报错，但会多做一次关键词抽取 LLM 调用——两段式的零额外成本前提被破坏，务必断言 param 预置成功。
- **引擎返回形态不稳定**：`aquery_data` 返回统一走 dict/getattr 兼容 helper，不要假定全是对象或全是 dict。
- **缓存命中**：引擎 query 缓存命中返回 str，无检索无 citations——citations 置空 + 前端隐藏，不能报错。
- **`[n]` 与 citations 并存**：正文里引擎原生文档级引用 `[n]` 照常渲染，不要试图剥离它；材料级面板与它职责不同、互不干扰。
- **快照时序**：citations 快照必须与回答正文同批落库，避免"正文有了快照没有"的中间态。

### 📖 学习重点
能说清：为什么两段式让"引用展示块 = 答案依据块"（同一检索结果既进 prompt 又进 citations，天然对齐零近似）？为什么句级标注收窄为材料级是精度与稳定性的权衡（遵循率 77~90% 波动 vs 引擎原生零模型依赖）？为什么 citations 必须落库快照而不是历史消息重新检索（检索结果随库变化，快照才是当时依据）？

## 实现记录（2026-12-12 完成）

### 新增/改动
| 文件 | 内容 |
|---|---|
| `migrations/007_citations.sql` | conversation_message 加 citations JSONB 列（可空，仅 assistant 携带） |
| `services/query_service.py` | 新增 `build_citations`（aquery_data → 卡片组装，snippet 截 600 字符/描述截 400）与 `retrieve_citations`（两段式第一段，返回 citations + keywords）；`stream_answer` 增加 hl/ll_keywords 预置参数；`save_message` 透传 citations |
| `routers/query.py` | SSE 新增 `citations` 事件（meta 之后、token 之前）；三次 assistant 落库（正常/断开/异常）均带 citations 快照；历史消息接口返回 citations（JSONB 反序列化） |
| `repos/conversation_repo.py` | save_message / list_messages 支持 citations 列 |
| `tests/check_stage1_citations.py` | 端到端验证脚本（真 HTTP） |

### 实测结论（`tests/check_stage1_citations.py` 4 步全过）
- citations 事件：chunks=1 / entities=5 / relations=4，chunk 片段命中文档特有词（检索真实发生）；
- 快照回放：assistant 消息带 citations 落库，历史接口返回结构化对象；
- 缓存命中路径：流正常结束、无报错（实测未命中缓存时 citations 照常下发——检索与生成同库状态下引用仍有效）；
- 全量 pytest 13/13 绿。
- **两段式成本确认**：服务日志显示关键词抽取 LLM 调用只发生一次（第二次 aquery 预置 keywords 跳过抽取），检索跑两遍（aquery_data + aquery，结果一致）——零额外抽取成本成立。

### 实现坑（已踩已修）
- **包装层漏透传**：路由调的是 `query_service.save_message`（非 repo 直调），包装层没同步加 citations 参数导致 TypeError——改仓储签名时必须检查服务层包装；
- **asyncpg JSONB 默认返回 str**：历史接口需 `json.loads` 反序列化后再下发。

### 遗留
- `Rerank is enabled but no rerank model is configured` 警告照常出现（引擎默认 enable_rerank=True），未部署 rerank 模型时建议在 Stage 4 配置体系里收口（档位开关置灰）。
