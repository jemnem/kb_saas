# MVP2 功能设计方案（修正版）：片段收藏 · 片段级溯源 · 完整配置体系

> 2026-12-12 建，基于 MVP2 规划的三处需求修正。本方案**取代** [MVP2规划.md](MVP2规划.md) 中对应功能的设计，未修正部分（会话重命名/删除/整会话复制、SSE 事件框架、过关标准原则）继续沿用。
>
> **2026-12-12 三次修正（已同步到原型并验证）**：① 溯源交互从"整段高亮"改为**段末编号标记 + 点击弹溯源详情弹窗**；② 收藏交互定稿为**豆包式**（右上角「收藏」触发 → 每轮 checkbox 默认全选、支持全选/全反选 → 完成收藏以 Markdown 存入收藏夹，可编辑/改名/删除），并**移除「复制会话」**（与收藏职责重复，单条复制沿用 MVP1 已有实现）；③ 新增"回答配置放置位置评估"（见功能三末尾）。原型已全部实现并通过浏览器验证。
>
> **2026-12-12 四次修正：溯源收窄为引擎原生材料级**——放弃段末编号标记+[cN]标注+回配兜底的句级溯源（遵循率 77~90% 波动，详见 git 历史 stage-1 冒烟实现记录），改用 aquery_data 两段式查询的材料级溯源（引用展示块=答案依据块，引擎原生、零模型依赖）；功能二的标注方案移入 Backlog。
>
> **原型拆分（2026-12-12）**：MVP2 交互原型位于 [../prototypes/mvp2-prototype.html](../prototypes/mvp2-prototype.html)（含 MVP1 基线 + MVP2 功能）；纯 MVP1 原型回退为 [../prototypes/mvp1-prototype.html](../prototypes/mvp1-prototype.html)（git 版 stage7-prototype）。本方案后续改动同步目标为 mvp2-prototype.html。
>
> 引擎事实依据（1.5.8 已验证）：`aquery` 支持自定义 `system_prompt`（替换 rag_response 模板）；`aquery_data` 返回带序号的 chunks / entities / relationships / references；引用去重只认 file_path（chunk 级引用引擎原生不支持）。

## 修正总览

| # | 原方案 | 修正后 | 核心变化 |
|---|---|---|---|
| 1 | 整会话收藏（favorited 字段） | **片段收藏 → 独立摘录文档**（可选多轮片段，整合为独立存储的文档，可查看/编辑/改名/删除） | 收藏对象从"会话"变为"消息片段集合"；产物从"标记"变为"文档"；会话级 favorited 字段**取消** |
| 2 | 引用条目级溯源（[n] → 文档 → 展开 chunks） | **回答片段级溯源**：每个结论段末尾挂**编号标记**（1、2…），用户**点击标记**弹出溯源详情弹窗（chunk / entity / edge 卡片）；不做整段高亮 | 溯源锚点从"引用条目"变为"回答内容片段"；查看动作为**用户主动点击标记** |
| 3 | 三项基础配置（mode/response_type/user_prompt） | **完整可配置参数体系**（三层：用户常用 / 进阶档位 / 全局运维） | 补 top_k / chunk_top_k / 上下文轮数 / token 预算档位等 |

---

## 功能一：片段收藏 → 独立摘录文档

### 1.1 概念模型

```mermaid
graph LR
    A[会话中的消息] -- 勾选若干轮片段 --> B[摘录选择模式]
    B -- 生成 --> C[摘录文档 excerpt]
    C --> D[独立存储 · 完全脱离原会话]
    D --> E[查看 / 编辑 / 重命名 / 删除]
    A -- 删除原会话 --> F[摘录不受影响]
```

- **摘录文档（excerpt）**：用户从会话中挑选的一条或多条消息，按时间正序整合成的 Markdown 文档。
- **归属**：个人资产（`user_id` 归属），不是租户共享资源；同一租户内他人不可见。
- **与原会话解耦**：摘录只拷贝内容 + 记录来源引用（溯源用），删除原会话/消息不影响摘录。

### 1.2 数据模型（migration 007_excerpt.sql）

```sql
CREATE TABLE excerpt (
  id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id     UUID NOT NULL REFERENCES tenant(id),
  user_id       UUID NOT NULL REFERENCES "user"(id),      -- 个人归属，查询一律带此过滤
  kb_id         UUID NOT NULL REFERENCES kb(id),
  title         VARCHAR(120) NOT NULL,                    -- 可改名
  content       TEXT NOT NULL,                            -- 整合后的 Markdown；第一阶段为只读快照，不可修改
  source_session_id  VARCHAR(64),                          -- 来源会话（纯溯源展示，外键不约束）
  source_msg_refs    JSONB NOT NULL DEFAULT '[]',          -- [{msg_role, msg_created_at, seq}] 来源定位
  created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX idx_excerpt_user ON excerpt(tenant_id, user_id, kb_id, updated_at DESC);
```

> 不存 favorited；`source_msg_refs` 只做展示性溯源（"来自会话 X 的第 3-5 轮"），不做外键级联——解耦是有意设计。

### 1.3 交互流程（弹窗式收藏 + 第一阶段列表操作，2026-12-12 定稿；原型已实现并验证）

**第一阶段范围**：聚焦核心操作可用性与稳定性，**明确不做**收藏分类、标签、批量操作、内容编辑——收藏内容是收藏时的快照，仅名称可修改。

| 场景 | 交互 |
|---|---|
| 触发 | 会话页右上角「收藏」按钮 → 打开**收藏弹窗**：弹窗内列出当前会话全部一问一答轮次，每条条目**居左垂直居中位置展示 checkbox**，**默认全选** |
| 弹窗内控件 | **全选** / **反选** / **单独勾选** / **完成**（确认后直接执行批量收藏）；底部实时显示「已选 N 轮」，选中行高亮描边 |
| 保存 | 点「完成收藏」→ **直接落库**（默认标题 `收藏 · 会话标题 · HH:mm`，无保存前预览弹窗，路径最短）→ toast + 跳转收藏夹列表；名称后续在列表行内改名 |
| 列表操作 | 会话栏「收藏夹」tab，按更新时间倒序；条目 hover 出现**行内「✎ 重命名」/「✕ 删除」**：重命名 = 行内编辑（Enter 提交 / Esc 取消，仅改名称）；删除 = 确认弹窗（不可恢复提示，删除后列表收敛） |
| 详情查看 | 点击条目打开**只读详情**（Markdown 渲染快照，无编辑/保存入口），仅「关闭」按钮 |

**体验要点**：选择操作收敛在单一弹窗内，不干扰聊天主界面；默认全选 + 一键反选把"批量收藏全部"压缩为 2 次点击（开弹窗→完成）；选中状态即时反馈（行高亮 + 计数实时刷新）。

**配套调整**：移除「复制会话」按钮（与收藏职责重复；整会话内容可通过收藏获得）；单条回答复制沿用 MVP1 已有实现（hover 消息出现复制按钮），不在本批范围。

**边界**：生成中的轮次不进入弹窗（该轮未完成）；保存前至少勾选 1 轮；单条收藏上限（轮数 ≤ 50 / 内容 ≤ 100KB，超限提示拆分）；收藏数量软上限（如 100 条/用户）。

### 1.3b 收藏详情页展示方案对比（两案，2026-12-12 评估）

| 维度 | 方案一：对话流原生形式 | 方案二：标准 Markdown 渲染（✅ 推荐） |
|---|---|---|
| 展示形态 | 复用聊天气泡样式还原问答（左 AI / 右用户、头像、引用块） | 文档化渲染：`## 用户 / ## 助手` 分节标题 + 正文 Markdown |
| 实现成本 | **中偏高**：需**结构化快照存储**（role/text 数组）才能忠实还原对话流；从 Markdown 字符串反解不可靠 | **低**：存储本体就是 Markdown 字符串，markdown-it 渲染即内容本身，零转换 |
| 体验优势 | 临场感强，"复现当时对话"；视觉与聊天页一致 | 结构清晰、阅读效率高；可复制/打印/导出；长内容定位方便 |
| 体验劣势 | 文档感弱，复制/导出不友好；快照脱离原会话后头像/引用跳转语义断裂 | 缺少对话临场感；问答以标题分节略显"文档化" |
| 适配性 | 与聊天 UI 强耦合；未来导出/分享/检索需二次建模 | 与存储格式一一对应；导出/分享/全文检索天然适配；契合"收藏夹 = 文档化管理"定位 |
| 一致性风险 | 渲染样式随聊天 UI 演进漂移，历史快照可能"变样" | 渲染器升级对存量快照无损 |

**推荐：方案二**。理由：① 收藏数据本体就是 Markdown，渲染即内容，成本最低、无失真；② 用户定位是"人为管理的内容资产"，文档化形态契合收藏夹定位；③ 方案一需改存储模型（结构化快照），与第一阶段极简原则冲突。方案一不废弃——未来「对话回放」增强可基于结构化快照另立数据模型，两者共存。

原型详情页已按方案二实现：标题 + 「Markdown 渲染」标签 + 只读渲染区（标题/列表/引用/加粗/行内代码）+ 关闭按钮。

### 1.4 接口清单（权限沿用 `tenant_workspace` + user_id 隔离）

| 接口 | 说明 |
|---|---|
| `POST /kb/{kb_id}/excerpts` | body: `{title?, messages:[{session_id, msg_created_at, seq}]}`；服务端按引用回读消息整合 Markdown（**以服务端回读为准，防前端篡改**）；title 缺省由服务端生成默认标题 |
| `GET /kb/{kb_id}/excerpts` | 本人摘录列表（分页） |
| `GET /kb/{kb_id}/excerpts/{id}` | 详情（只读快照） |
| `PATCH /kb/{kb_id}/excerpts/{id}` | **第一阶段仅允许 title**；content 不可修改（快照语义），请求体含 content 返回 422 |
| `DELETE /kb/{kb_id}/excerpts/{id}` | 删除 |

实现路径：migration → `repos/excerpt_repo.py` → `routers/excerpts.py`（服务层内联，无复杂业务规则不单开 service）→ 前端选择模式 + 摘录视图 → 集成测试（含跨用户 404 断言）。

---

## 功能二：回答片段级溯源（chunk 精准定位 + entity/edge 探索）

> 本节句级标注方案已收窄为引擎原生材料级溯源，现行设计见 [stage-1](stage-1-引擎原生溯源链路.md) 与 [stage-3](stage-3-前端溯源交互与配置面板.md)。

### ~~2.1 方案：生成期标注为主，相似度回配兜底~~（已收窄，保留作 Backlog 依据）

```mermaid
graph TB
    A[两段式查询：aquery_data 先检索] --> B[自定义 system_prompt 注入标注规范]
    B --> C[流式生成：每个结论片段末尾标注依据序号]
    C -->|模型输出 [c3] [E2] [R5] 等标记| D[解析标记 → 映射 chunk/entity/edge 对象]
    C -->|漏标片段| E[回配兜底：片段 × chunks 相似度匹配]
    D --> F[annotations 结构化事件 → 前端片段高亮 + 点击浮层]
    E --> F
```

**主方案（精确，零近似）**：引擎 `aquery` 的 `system_prompt` 参数可整体替换 rag_response 模板。自定义模板保留 `context_data / response_type / user_prompt` 槽位，附加标注规范：

> "上下文中每个文本块、实体、关系按出现顺序编号。回答时，每个结论句末尾用 `[cN]` 标注所依据的文本块序号；来自图谱的结论用 `[eN]`（实体）/`[rN]`（关系）标注。"

context 渲染中 chunks / entities / relationships 均为逐行 JSON（模型可见行序），标注序号即行号 → 我们持有同序的 `aquery_data` 返回数组，**标记 ↔ 对象精确对齐**（token 预算截断后引擎会按最终渲染重排，两边看到的是同一份最终 context，序号一致）。

**兜底方案（漏标回配）**：生成完成后，未标注的句子按句切分，与依据 chunks 做字符重叠 + embedding 相似度匹配（embedding client 已就绪，embedding 调用便宜且可批量），匹配成功则补标注；无法匹配则该句降级为文档级（现引用条目）。

**entity/edge 溯源可行性结论：可行**。`aquery_data` 返回 entities/relationships（含 entity_name/type/description/source_id/weight 等），mix 模式下图谱上下文同样进入 prompt 且逐行有序号 → 同一标注机制即可覆盖。点击实体/关系标注 → 打开知识图谱视图定位高亮（前端已有搜索定位能力可复用）。

### ~~2.2 数据结构（SSE `annotations` 事件，取代 citations）~~（已收窄，保留作 Backlog 依据）

```jsonc
{
  "annotations": [
    {
      "seg_text": "限流基于 PG 窗口表实现固定窗口计数",     // 回答中的片段
      "sources": [                                        // 一个片段可对应多个来源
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
  "references": [ {"ref_id": "1", "file_path": "…", "doc_id": "…"} ]  // 文档级兜底列表保留
}
```

### ~~2.3 前端交互~~（已收窄，见 [stage-3](stage-3-前端溯源交互与配置面板.md)）

| 场景 | 交互 |
|---|---|
| 编号标记 | 每个有依据的结论段**末尾挂一个小型编号标记**（如 `1`、`2`，无标注段正常渲染，不做整段高亮/下划线）；标记为主动点击入口 |
| 点击标记 | **弹出溯源详情弹窗**（右下浮层）：该片段依据的来源卡片列表——chunk 卡（headings + snippet + chunk_id）、实体卡（名称/类型/描述/来源 chunk）、关系边卡（src→tgt/关键词/描述）；一片段多来源并列展示 |
| 图谱跳转 | entity/edge 卡内「在图谱中查看」按钮 → 打开知识图谱视图定位该实体/关系 |
| 降级路径 | 模型未遵循标注（整条回答无有效标记）→ 整条回答退化为引用条目级（现方案 UI：文档级 chip 可展开 chunk），不报错 |

**边界**：bypass / 缓存命中路径无 annotations（同前）；历史消息重放展示已落库的 annotations 快照（随消息落库）；流式中标记随所在段落完成即出现（不等 done）；标记编号为回答内顺序号，与 annotations 数组一一对应。

### ~~2.4 实现路径~~（已收窄，保留作 Backlog 依据）

1. **冒烟先行**（关键风险验证）：`tests/check_annotation_smoke.py` —— 对 3-5 个典型问题实测自定义 prompt 下 `[cN]/[eN]/[rN]` 标注遵循率与序号对齐准确率；不达标（<90% 结论被标注）则主方案降级为"回配为主"，实现路径不变。**已完成（2026-12-12，详见 git 历史 stage-1 冒烟实现记录）：遵循率 77~90% 波动未达硬标准、序号在界率 100%、对齐校验通过 → 判定回配为主、标注为增强，实现路径不变**；
2. `query_service`：自定义 system_prompt 构造 + 标注解析器 + 回配兜底 + `annotations`/`references` 事件；
3. 落库：assistant 消息附 annotations 快照（conversation_message 加 JSONB 列或独立列，migration 007 同批）；
4. 前端：片段分段渲染 + 高亮 + 浮层 + 图谱跳转；
5. 集成测试：标注解析/序号对齐/降级路径/落库回放。

---

## 功能三：完整可配置参数体系

三层设计原则：**用户常用项进主界面、进阶项进折叠档位区、运维项只走环境变量**。所有用户可见参数白名单校验、缺省维持现值、契约向后兼容。

### 3.1 用户常用层（主界面平铺）

| 参数 | 引擎字段 | UI 术语 | 取值 | 默认 | 说明 |
|---|---|---|---|---|---|
| 检索范围 | `mode` | 标准 / 全局 / 深挖 / 混合检索 / 快速回答 / 直答 | mix / global / local / hybrid / naive / bypass | mix | hybrid 为补漏项（local+global 轮替融合） |
| 回答格式 | `response_type` | 详述 / 要点 / 简短 | Multiple Paragraphs / Bullet Points / Single Paragraph | Multiple Paragraphs | |
| 自定义要求 | `user_prompt` | 输入框 | ≤ 500 字 | 空 | 注入 prompt 模板 |
| 上下文记忆 | 业务层 `conversation_history` | 0 / 3 / 5 / 10 轮 | 整数 | 5 轮 | 我们自己的历史注入策略，非引擎参数；0 = 无记忆单轮问答 |

### 3.2 进阶层（「高级选项」折叠区，档位制不裸数字）

| 参数 | 引擎字段 | UI 术语 | 档位映射 | 默认 | 说明 |
|---|---|---|---|---|---|
| 检索广度 | `top_k` | 窄 / 标准 / 宽 | 30 / 60 / 100 | 标准（60） | 图谱实体/关系候选量 |
| 引用密度 | `chunk_top_k` | 少 / 标准 / 多 | 6 / 12 / 24 | 标准（12） | 进 prompt 的向量块数量，直接影响溯源丰富度与 token 成本 |
| 回答预算 | `max_total_tokens` | 精简 / 平衡 / 详尽 | 3000 / 引擎默认 / 8000 | 平衡 | 上限保护，超预算截断 |
| 图谱配比 | `max_entity_tokens` / `max_relation_tokens` | 跟随回答预算 | 按比例派生 | 引擎默认 | 不独立暴露，随预算档位联动 |
| 重排序 | 全局 rerank 配置 | 开 / 关 | boolean | 跟全局 | 开启需部署 rerank 模型，未部署时置灰提示 |

### 3.3 全局运维层（环境变量 / 配置文件，不进 UI）

| 参数 | 说明 | 现状 |
|---|---|---|
| `CHUNK_SIZE` / `CHUNK_OVERLAP` | 入库切块大小/重叠，决定 chunk 粒度 | 引擎环境变量，MVP2 不动 |
| `MAX_ASYNC` / `LLM_MAX_CONCURRENCY` | 入库并发闸门 | 已配置（=8） |
| embedding 模型/端点 | 全阶段一致性硬约束 | 已配置（SiliconFlow bge-m3） |
| rerank 模型 | 进阶层"重排序"开关的后端 | 未部署，开启前置条件 |
| `LLM_THINKING` | 思考模式开关 | 已配置 disabled |
| `user_prompt_prefix` | user_prompt 注入前缀 | 引擎默认 |
| 限流/配额 | `RATE_LIMIT_*` / `QUOTA_*` | 已配置 |

**配置生效规则**：用户参数仅作用于单次请求（随 `QueryIn` 传入，不落用户偏好表，MVP2 不做记忆用户设置）；`bypass` 模式下检索类参数无效；进阶档位越界走白名单校验 422。

### 3.4 实现路径

`QueryIn` 扩展为完整参数模型（全部 Optional + 白名单枚举校验）→ `query_service` 组装 QueryParam（业务层 history 轮数参数化）→ 前端选项面板两段式布局（常用平铺 + 高级折叠）→ 档位↔数值映射表前后端共用一份常量 → 契约测试（缺省全等回归 + 非法值 422）。

### 3.5 回答配置的放置位置评估

现状：配置面板放在**输入区内**（quota-line 上方折叠面板）。评估如下：

| 方案 | 展示效果 | 用户触达性 | 优点 | 缺点 | 结论 |
|---|---|---|---|---|---|
| A · 现状：输入区内折叠面板 | 弱（折叠态仅一行小入口） | 低——新用户不易发现；展开会挤压输入区高度 | 实现简单，与输入语境近 | 挤占输入区空间；折叠入口视觉权重低；长会话时每次输入都要面对它 | 仅作兜底 |
| B · **chat-head 常驻按钮 + 右侧抽屉** | 强（顶栏常驻图标按钮，永不消失） | 高——顶栏是视觉动线必经处，进页即可见 | 不占输入区；抽屉承载完整三层参数（常用+高级）有充足空间；设置后顶栏可显示当前组合摘要 | 抽屉与输入有一步之隔，微调选项多一次点击 | **推荐：作为正式实现方案** |
| C · 会话级齿轮 + popover | 中 | 中——齿轮图标语义不直观 | 轻量 | 空间小放不下高级档位；popover 易被误关 | 否 |
| D · 每消息内联 | 强 | 高 | 逐条微调 | 重复渲染、视觉噪音大；配置是"会话级意图"不是"消息级" | 否 |

**推荐方案 B（原型已按此实现并验证）**：chat-head 右侧放 `⚙ 回答设置` 常驻按钮，点击从右侧滑出抽屉（Element Plus Drawer），常用参数平铺 + 高级档位折叠；选择即时生效（作用于下一次提问）。当前组合摘要以绿色 chip 常驻顶栏（如 `标准 · 详述 · 记忆5轮`），无需打开抽屉即可确认。

---

## 实施阶段总览（一次一步，每步验收）

> 详细任务拆分已按 MVP1 stage 文档方式输出到本目录，阶段编号对应：D1→[stage-1](stage-1-引擎原生溯源链路.md)、D2→[stage-2](stage-2-摘录收藏全链路.md)、D3→[stage-3](stage-3-前端溯源交互与配置面板.md)、D4→[stage-4](stage-4-完整配置体系.md)、D5→[stage-5](stage-5-回归与走查.md)；[stage-0](stage-0-MVP2目标与范围总览.md) 为范围总览。

| 阶段 | 内容 | 关键产出 | 详细文档 |
|---|---|---|---|
| D1 | 溯源链路：两段式查询 + citations 事件 + 落库快照 | aquery_data 检索 + keywords 预置流式生成 + citations JSONB 快照 | [stage-1](stage-1-引擎原生溯源链路.md) |
| D2 | 摘录文档全链路 | migration 007 + excerpt 接口 + 每轮 checkbox 勾选 + 摘录视图 | [stage-2](stage-2-摘录收藏全链路.md) |
| D3 | 前端溯源交互 | 回答末尾依据来源面板（chunk/实体/关系卡）+ 图谱跳转（配置面板按 3.5 方案 B 落地为抽屉） | [stage-3](stage-3-前端溯源交互与配置面板.md) |
| D4 | 配置体系 | QueryIn 参数模型 + 两段式选项面板 + 契约测试 | [stage-4](stage-4-完整配置体系.md) |
| D5 | 回归与走查 | 全链路手工走查 + pytest 全绿 | [stage-5](stage-5-回归与走查.md) |

## 主要风险

| 风险 | 应对 |
|---|---|
| 模型标注遵循率不足（doubao-seed 对自定义 prompt 的 [cN] 遵循） | 句级标注已收窄移入 Backlog（四次修正）；现行材料级溯源引擎原生，不依赖模型遵循 |
| 标注使回答文本混入标记字符 | 解析后从正文剥离再渲染；落库存剥离后文本 + annotations 快照分离 |
| 自定义 system_prompt 与引擎升级不兼容 | 锁版本 1.5.8；模板保留引擎槽位约定，升级时回归 |
| 摘录与消息双份数据一致性 | 摘录是拷贝非引用，明确"删会话不影响摘录"为产品行为并写入文案 |
