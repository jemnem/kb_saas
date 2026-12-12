# Stage 3 — 片段级溯源后端（D2：标注解析 + 回配兜底 + annotations 事件）

> 本文拆自《[MVP2功能设计方案-修正版.md](MVP2功能设计方案-修正版.md)》功能二 §2.1~§2.2 / §2.4。前置依赖：[Stage 1 冒烟结论](stage-1-溯源标注冒烟.md)（决定主/兜底权重）与 [Stage 2](stage-2-摘录收藏全链路.md)；上一阶段未过关不要进入本阶段。

### 阶段目标
在 [query_service.py](../../src/app/services/query_service.py) 落地"生成期标注为主（或按冒烟结论调整权重）、相似度回配兜底"的片段级溯源后端：解析生成文本中的 `[cN]/[eN]/[rN]` 标记 → 映射为 chunk/entity/edge 对象 → 通过 SSE `annotations` 事件下发 → 随 assistant 消息落库快照。

### 前置知识
- **主方案**：自定义 `system_prompt`（保留 `context_data / response_type / user_prompt` 槽位 + 标注规范），模型在结论句末尾标 `[cN]/[eN]/[rN]`；我们持有同序的 `aquery_data` 数组，标记 ↔ 对象精确对齐（序号即行号）。
- **兜底方案**：生成完成后，未标注句子按句切分，与依据 chunks 做字符重叠 + embedding 相似度匹配（embedding client 已就绪，可批量调用）；无法匹配则该句降级为文档级（现引用条目）。
- **Stage 1 冒烟结论（2026-12-12，详见 stage-1 实现记录）：回配为主、标注为增强**——遵循率 77~90% 波动未达 90% 硬标准，但序号在界率 100% / 残留 0 / 对齐校验通过，标注体系可信；回配是必须组件，标注命中即精确引用。实测标注格式为单标记链式 `[cN][eN][rN]`（句末标点前），解析器以此为主、兼容逗号变体。
- **两段式查询复用**：先 `aquery_data` 检索，再复用同一组关键词参数 `aquery` 流式生成（Stage 1 已验证），引用与实际使用 chunk 精确对齐、零额外 LLM 成本。

### 🔧 具体任务
1. **自定义 system_prompt 构造**：槽位保留 + 标注规范注入（模板按 Stage 1 实测变体调整）；
2. **标注解析器**：从流式/完整文本中提取 `[cN]/[eN]/[rN]` 标记（含实测变体格式），映射 `aquery_data` 返回对象，**解析后从正文剥离标记再落库渲染**；
3. **回配兜底**：未标注句子的相似度匹配 + 补标注 + 无法匹配降级文档级；
4. **SSE 事件改造**：新增 `annotations` 事件（取代 citations，meta 之后、token 之前或随流分段下发；数据结构见修正版方案 §2.2），`references` 文档级兜底列表保留；
5. **落库**：assistant 消息附 annotations 快照（conversation_message 加 JSONB 列，migration 007 同批或顺延 008）——历史消息重放直接读快照，不再重新解析；
6. **降级路径**：模型未遵循标注（整条回答无有效标记）→ 整条回答退化为引用条目级（文档级 chip），不报错。

### annotations 事件数据结构（SSE）
```jsonc
{
  "annotations": [
    {
      "seg_text": "限流基于 PG 窗口表实现固定窗口计数",
      "sources": [
        {"type": "chunk", "chunk_index": 2, "chunk_id": "doc-x-chunk-002",
         "file_path": "架构设计-限流与配额.md", "headings": "§2 API 限流",
         "snippet": "基于 PG 窗口表实现固定窗口计数…"},
        {"type": "entity", "name": "rate_limit_window", "entity_type": "component",
         "description": "限流窗口表…", "source_id": "chunk-9f3a21"},
        {"type": "edge", "src_id": "rate_limit_window", "tgt_id": "quota_service",
         "keywords": "协同防护", "description": "…"}
      ]
    }
  ],
  "references": [ {"ref_id": "1", "file_path": "…", "doc_id": "…"} ]
}
```

### 需要实现的文件或模块
| 文件 | 职责 |
|---|---|
| `src/app/services/query_service.py` | 自定义 prompt 构造、两段式查询、标注解析器、回配兜底、annotations/references 事件 |
| `src/app/routers/query.py` | SSE 新增 annotations 事件 |
| `migrations/00X_annotations.sql`（007 同批或 008） | conversation_message 加 annotations JSONB 列 |
| `src/app/repos/conversation_repo.py` | 快照存取 |
| `tests/integration/` | 标注解析 / 序号对齐 / 降级路径 / 落库回放断言 |

### ✅ 验证方式
集成测试全绿 + 手工验证：提问后 SSE 流出现 annotations 事件且 `seg_text` 与回答片段一一对应；点击编号对应的 sources 与 `aquery_data` 返回一致；剥离标记后的回答正文干净无 `[cN]` 残留；缓存命中路径无 annotations 不报错；断开重进后历史消息重放快照正常。

### 常见坑
- **标记混入回答正文**：解析后必须从正文剥离再渲染、再落库；落库存"剥离后文本 + annotations 快照"两份分离数据。
- **序号错位**：token 预算截断后引擎按最终渲染重排，解析必须以"我们发给引擎的同一份最终 context"为基准；冒烟阶段已验证一致性，实现时别二次重排。
- **流式中标记何时下发**：标记随所在段落完成即出现（不等 done），分段解析要在流式 buffer 上做增量匹配。
- **引擎返回形态不稳定**：`aquery_data` 返回的 chunks/entities/relationships 读取统一走 dict/getattr 兼容 helper（1.5.8 实测既有 dict 也有对象）。
- **`[n]` 与 `[cN]` 混淆**：正文里引擎原生文档级引用 `[n]` 与我们的 chunk 标注并存，解析器要区分，别把 `[1]` 当 `[c1]`。
- **缓存命中**：引擎 query 缓存命中返回 str，无检索无标注——annotations 置空 + 前端隐藏，不能报错。

### 📖 学习重点
能说清：为什么主方案"精确、零近似"（标记与对象共享同一份最终 context）？回配兜底的匹配策略与降级边界？为什么 annotations 必须落库快照而不是历史消息重新解析？

## 实现记录

> 完成后填写：实际实现的解析/回配细节、实测遵循率与降级率、migration 编号确认。
