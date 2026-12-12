# MVP2 待解决问题

> 惯例沿用《docs/MVP1待解决问题.md》：评估新问题往这里追加，解决后标记 ✅ 并注明方案。

## 1. 溯源功能的价值与交互待定（2026-12-12 暂缓出 MVP2 范围）

**状态**：⏸ 暂缓——用户判断"还没有想好其价值和交互"，不在 MVP2 实现

**背景**：溯源作为 MVP2 功能二经历了三轮方案演进（面板堆叠 → 四级渐进展开 → 证据锚点+证据带+统一浮卡），交互方案的"层级深度"问题已解决，但功能本身的**价值判断**（用户是否真的需要材料级溯源）与**交互形态**仍未收敛，用户决定暂缓。

**已沉淀的资产**（重启时按 stage-1 文档重建，实现路径已验证、无探索风险）：

| 资产 | 位置 | 状态 |
|---|---|---|
| Stage 1 冒烟结论 | [stage-1 实现记录](stage-1-引擎原生溯源链路.md)：序号在界率 100%、两段式零额外成本等引擎事实 | ✅ 已沉淀，重建的核心依据 |
| 实现蓝本 | [stage-1 文档](stage-1-引擎原生溯源链路.md)：migration/服务层/SSE 事件/落库的完整任务拆分与踩坑记录 | ✅ 保留（曾实现于 commit 841f8a4，2026-12-12 rollback 已回退代码） |
| 交互原型（第三版：锚点+证据带+统一浮卡） | [docs/prototypes/mvp2-prototype.html](../prototypes/mvp2-prototype.html)（主原型已实现完整交互）与 [docs/prototypes/mvp2-trace-ux-proposal.html](../prototypes/mvp2-trace-ux-proposal.html)（提案蓝本） | ✅ 保留，作为重启时的交互参考 |
| 句级标注方案（段末标记+回配兜底） | 三轮实测数据与设计，见 git 历史与 stage-1 文档 | 归档，重启时可复用 |

**重启时需要做的事**：
1. **重建后端管线**：migration（citations JSONB 列）+ query_service（retrieve_citations/build_citations + keywords 预置）+ query.py（SSE citations 事件 + 落库快照）——按 stage-1 文档实现，git 历史中 841f8a4 有完整可参考的实现代码；
2. 前端溯源交互（Stage 3 文档中标注暂缓的任务清单已完整保留，含实现要点与验证方式）；
3. 后端小增强：`build_citations` 的 entities/relationships 补 `source_id` 字段（~10 行）。

**明确不做（重启时同样适用）**：句级标注作为主路径（遵循率不稳，只作未来增强）；在线文档阅读/页码跳转；docx 新格式解析。
