# MVP2 待解决问题

> 惯例沿用《docs/MVP1待解决问题.md》：评估新问题往这里追加，解决后标记 ✅ 并注明方案。

## 1. 溯源功能的价值与交互待定（2026-12-12 暂缓出 MVP2 范围）

**状态**：⏸ 暂缓——用户判断"还没有想好其价值和交互"，不在 MVP2 实现

**背景**：溯源作为 MVP2 功能二经历了三轮方案演进（面板堆叠 → 四级渐进展开 → 证据锚点+证据带+统一浮卡），交互方案的"层级深度"问题已解决，但功能本身的**价值判断**（用户是否真的需要材料级溯源）与**交互形态**仍未收敛，用户决定暂缓。

**已沉淀的资产**（实现蓝本见 git 历史 841f8a4 与本文附录 A，实现路径已验证、无探索风险）：

| 资产 | 位置 | 状态 |
|---|---|---|
| 冒烟结论（2026-12-12） | 序号在界率 100%、两段式零额外抽取成本等引擎事实，见本文附录 A | ✅ 已沉淀，重建的核心依据 |
| 实现蓝本 | 本文附录 A：后端重建要点 + 前端交互任务清单；完整原文见 git 历史 841f8a4 | ✅ 保留（曾实现于 commit 841f8a4，2026-12-12 rollback 已回退代码） |
| 交互原型（第三版：锚点+证据带+统一浮卡） | [docs/prototypes/mvp2-prototype.html](../prototypes/mvp2-prototype.html)（主原型已实现完整交互）与 [docs/prototypes/mvp2-trace-ux-proposal.html](../prototypes/mvp2-trace-ux-proposal.html)（提案蓝本） | ✅ 保留，作为重启时的交互参考 |
| 句级标注方案（段末标记+回配兜底） | 三轮实测数据与设计，见 git 历史 841f8a4 | 归档，重启时可复用 |

**重启时需要做的事**：
1. **重建后端管线**：migration（citations JSONB 列）+ query_service（retrieve_citations/build_citations + keywords 预置）+ query.py（SSE citations 事件 + 落库快照）——按本文附录 A 的后端重建要点实现，git 历史 841f8a4 有完整可参考的实现代码；
2. 前端溯源交互（任务清单已迁至本文附录 A，含实现要点）；
3. 后端小增强：`build_citations` 的 entities/relationships 补 `source_id` 字段（~10 行）。

**明确不做（重启时同样适用）**：句级标注作为主路径（遵循率不稳，只作未来增强）；在线文档阅读/页码跳转；docx 新格式解析。

## 2. Backlog —— 本批不做，按优先级/触发条件评估

> 2026-12-12 自《MVP2规划.md》迁入（原文档已删除）。新想法先记这里，不顺手实现；触发条件满足时重新评估再排期。

| 功能 | 优先级 | 来源 | 要点 / 触发条件 |
|---|---|---|---|
| 文档在线阅读（完整阅读器） | P1 | 2026-12-12 需求延后项 | 原始文件落盘 + PDF 原版式阅读/翻页/搜索；溯源全文视图（full_docs 全文 + chunk 高亮定位）可一并做；需迁移存文件 |
| SSE 生成与推送解耦 | P1 | MVP1待解决 #1 | LLM 消费移入独立后台任务攒全量落库，SSE 仅订阅转发；断开后继续生成完整回答（ChatGPT 行为）；需设计孤儿任务收尾 |
| 多模型分阶段路由 | P1 | 2026-12-11 结论 | 关键词抽取用最快最轻模型、生成用更强模型；依赖 SSE 解耦先完成；embedding 全阶段保持一致（硬约束） |
| 邀请成员 | P1 | 隐式租户预留 | 邀请接口 + 成员管理，补齐"个人自用 → 多人协作"升级路径 |
| embedding 基线不匹配引导 | P1 | MVP1待解决 #3 | 明确报错 + 引导重建 KB 的产品化处理 |
| embedding 多端点互备 | P1 | MVP1待解决 #3b | `EMBEDDING_BINDING_HOSTS=主,备` + 熔断轮替；备端点必须同名模型（硬约束）；仅瞬时故障切换 |
| 配额 credits 化 | P1 | MVP1待解决 #6 | 用量明细表（user/kind/tokens/时间），token × 换算率 = credits 扣减；`llm_client` 已统计 token，只差上报 |
| LLM trace 面板 | P1 | 主文档后续迭代 | 上线后第一件事：成本归因、prompt 复盘；数据独立表、管理后台只读展示 |
| AI-Agent-Friendly P0 | P1 | 改造方向 | 公开 OpenAPI 规范 + llms.txt + 错误码规范化 |
| 句级溯源（标注+回配） | P2 | 2026-12-12 收窄延后 | 段末编号标记 [cN]/[eN]/[rN] + 相似度回配；冒烟实测遵循率 77~90%、序号在界率 100%（机制可行，精度与稳定性权衡后延后）；依赖溯源功能先重启（见问题 1） |
| 跨库检索（多 KB 联合查询） | P2 | MVP1待解决 #4 | 用户明确提出多库联合查询时；聚合接口 = 并发多实例检索 → 融合重排 → 单流返回，成本与延迟显著上升 |
| 召回质量评估体系（RAG eval） | P2 | MVP1待解决 #8 | 开始调 prompt/换模型时；标注集 + 批量检索命中率/RAGAS；产品化阶段工作，不塞 pytest |
| MCP Server + PAT 鉴权 | P2 | Agent-Friendly P1 | Agent 接入需求出现时 |
| IM 网关 | P2 | 主文档后续迭代 | 用户要求在群里问答时 |
| 多实例分片 + 租约 fencing | P2 | 主文档后续迭代 | 单进程扛不住时 |
| 审计与合规 | P2 | 主文档后续迭代 | 企业客户提要求时 |

## 3. 明确不做

- 换 embedding 模型的自动迁移/重嵌入工具（只做"明确报错 + 引导重建"）；
- Redis 限流（升级触发条件：QPS 上千或限流查询挤占连接池，PG 窗口表方案已够用）；
- 支付层适配（Agent-Friendly P3）；
- 实例级权重互备（业界结论：embedding 无备模型概念，互备 = 同模型多供应商部署，见 MVP1待解决 #3 业界参照）。

## 附录 A · 溯源重启蓝本（后端重建要点 + 前端交互任务清单）

> 原溯源 stage-1（后端链路）与 stage-3（前端交互）阶段文档已随 2026-12-13 阶段重构删除，本文保留重启所需精华；完整原文与实现记录见 git 历史 commit 841f8a4。后端管线曾实现于 841f8a4 并通过 E2E（pytest 13/13 绿），同日 rollback。交互提案蓝本：`docs/prototypes/mvp2-trace-ux-proposal.html`。

### A.1 引擎事实与后端重建要点

**引擎事实（2026-12-12 冒烟已验证）**：
- **两段式机制可行、零额外抽取成本**：先 `aquery_data`（mode=mix 检索，得 chunks/entities/relationships + `metadata.keywords`），取 keywords 预置 `QueryParam`（hl/ll_keywords 非空即跳过关键词抽取 LLM，operate.py 已确认），再调 `aquery` 流式生成——同一检索结果既进 prompt 又进 citations，"引用展示块 = 答案依据块"天然对齐零近似；实测关键词抽取 LLM 调用仅一次；
- **aquery_data 返回结构**：chunks / entities / relationships / references + `metadata.keywords`；既有 dict 也有对象，读取统一走 dict/getattr 兼容 helper；返回数组与进入 prompt 的最终 context 行序对齐（校验通过）；
- **缓存命中返回 str 无检索过程**：无 aquery_data，citations 置空走隐藏路径；
- **`[n]` 文档级引用是引擎模板行为**：照常渲染，与材料级 citations 并存不冲突。

**重建清单**（曾实现于 841f8a4；新批摘录表已占用 migration 007 编号，重建时顺延新编号）：
| 位置 | 要点 |
|---|---|
| migration | conversation_message 加 citations JSONB 列（可空，仅 assistant 携带） |
| `services/query_service.py` | `retrieve_citations`（两段式第一段，返回 citations + keywords）+ `build_citations`（aquery_data → 卡片组装，snippet 截 600 字符/描述截 400）；`stream_answer` 增加 hl/ll_keywords 预置参数；save_message 透传 citations |
| `routers/query.py` | SSE 新增 citations 事件（meta 之后、token 之前），现有 references 文档级列表保留；三次 assistant 落库（正常/断开/异常）均带快照；历史消息接口返回 citations |
| `repos/conversation_repo.py` | save_message / list_messages 支持 citations 列 |
| 边界路径 | 缓存命中（引擎返回 str）与 bypass 模式：citations 置空下发（或不下发事件），前端隐藏面板，不能报错 |
| 小增强（~10 行） | build_citations 的 entities/relationships 补 `source_id` 字段（aquery_data 原生返回），前端浮卡"来源 chunk"据此映射 |

**实现踩坑（已踩已修）**：
- **包装层漏透传**：路由调 `query_service.save_message`（非 repo 直调），改仓储签名必须同步检查服务层包装，否则 TypeError；
- **asyncpg JSONB 默认返回 str**：历史接口需 `json.loads` 反序列化后再下发；
- **keywords 预置遗漏不报错**：但会多做一次抽取 LLM 调用，务必断言 param 预置成功；
- **快照时序**：citations 快照必须与回答正文同批落库，避免"正文有了快照没有"的中间态。

**citations 数据结构（SSE 事件与落库快照同构）**：`{ "citations": { "chunks": [{chunk_id, file_path, headings, snippet}], "entities": [{entity_name, entity_type, description, source_id}], "relationships": [{src, tgt, keywords, description}] } }`。

### A.2 前端交互任务清单（证据锚点 + 证据带 + 统一浮卡，2026-12-12 第三版定稿）
> 交互定稿：**让证据"长在答案上"**——三个组件替代面板堆叠，钻取机制全局收敛为一套浮卡。

1. **① 正文证据锚点**：回答文本中命中 citations 实体名 / 关系关键词的位置自动包点状下划线（TreeWalker 只处理文本节点、按名称长度降序贪心匹配、不破坏已有 HTML）；hover 150ms 预览浮卡、点击钉住（实线+底色）、再点关闭。**确定性字符串匹配，零模型依赖**——未命中就无锚点，宁缺毋滥；`.cite-exp`/引用展开块等区域排除不误标；
2. **② 证据带**：回答末尾一行横向胶囊（"依据来源" + 实体 pill ×N + 关系 pill ×N），**不含文档 pill**（文档级入口收敛到 [n] chips，避免同一文档在界面出现两次）；pill 点击打开浮卡；
3. **③ 统一浮卡**（一个组件三种模板）：
   - `ent`：实体名 + 类型标签 + 描述全文 + 来源 chunk 原文（3 行截断点击展开）+「在图谱中查看」（toast/真实跳图谱）；
   - `rel`：src→tgt + 关系关键词 + 描述 + 来源 chunk + 跳图谱；
   - `doc`：**[n] 引用 chips 点击触发**——按 file_path 过滤 citations.chunks，列出该文档全部来源 chunk（每条 §headings + 可展开原文）；文档不在依据集时降级提示"未出现在本次检索依据集中"；
   - 浮卡 body 级绝对定位（锚定触发元素，上方放不下翻下方、水平 clamp），空白处点击关闭，resize 重定位，切会话/重渲染时强制收起；
4. **下钻层级收敛为单链**：文档（[n] chip）→ chunk 列表（doc 浮卡）→ 原文（展开）；实体/关系 → 详情 + 来源 chunk + 图谱；
5. **降级语义**：直答 / bypass / 缓存命中 → 无锚点、无证据带、chips 不可展开浮卡内容（整体不渲染）；要点/简短模式答案未含实体名时无锚点（证据带仍在）；
6. **历史消息回放**：快照存材料数据（citations），锚点在渲染时重新匹配，行为与实时流一致。

**后端配套**：浮卡"来源 chunk"依赖 entities/relationships 的 `source_id` 字段（见 A.1 重建清单"小增强"行）；source_id 指向不在本次 chunks 集合的 chunk 时降级为 toast 提示。
