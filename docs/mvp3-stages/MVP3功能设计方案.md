# MVP3 功能设计方案

> 2026-12-14 初稿。范围见 [MVP3规划.md](MVP3规划.md)，文中标注的 D1~D5 为 2026-12-14 已确认的决策（结论见规划 §6）。

---

## §1 会话重命名与删除

### 1.1 交互定稿

| 操作 | 触发 | 行为 | 反馈 |
|---|---|---|---|
| 重命名 | 会话项 hover 出现 ✎ | 标题变为输入框，回车或失焦保存，Esc 取消 | 成功：标题即时更新；失败：还原原标题并提示 |
| 删除 | 会话项 hover 出现 ✕ | 弹确认框"确定删除会话「X」吗？全部对话记录将一并清除，不可恢复" | 成功：从列表移除；删除的是当前会话则清空右侧对话区 |
| 新会话（尚未提问） | 同上 | 仅本地改名或移除，不调接口 | 无 |

标题规则：去首尾空格后 1–50 个字；空白标题不保存。

### 1.2 数据模型（D4：完整会话表，会话归属用户）

新增 migration `009_conversation_session.sql`：

```sql
CREATE TABLE IF NOT EXISTS conversation_session (
    id           UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id    UUID NOT NULL REFERENCES tenant(id),
    user_id      UUID NOT NULL REFERENCES "user"(id),
    kb_id        UUID NOT NULL REFERENCES kb(id) ON DELETE CASCADE,
    title        VARCHAR(50) NOT NULL DEFAULT '新会话',
    title_custom BOOLEAN NOT NULL DEFAULT FALSE,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_conv_session_owner
    ON conversation_session (tenant_id, user_id, kb_id, updated_at DESC);

-- 历史对话不保留：消息表重建为直接关联会话
DROP TABLE IF EXISTS conversation_message;
CREATE TABLE conversation_message (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    conversation_id UUID NOT NULL REFERENCES conversation_session(id) ON DELETE CASCADE,
    role            TEXT NOT NULL CHECK (role IN ('user', 'assistant')),
    content         TEXT NOT NULL,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_conv_message
    ON conversation_message (conversation_id, created_at);
```

| 设计点 | 说明 |
|---|---|
| 会话归属 | 每个会话记录创建它的用户；列表、改名、删除、读历史都只对本人可见 |
| 会话何时创建 | 第一次提问时，后端保存用户消息前登记一行；不需要单独的"新建会话"接口 |
| 接口里的 `session_id` | 就是会话表的 `id`，前端字段名不变 |
| 标题 | 初始为「新会话」；保存第一条提问时，若用户没有手动改过名，自动取提问的前 30 个字 |
| `title_custom` | 用户手动改过名后为真，此后不再被自动标题覆盖 |
| `updated_at` | 每次保存消息时更新，会话列表按它倒序 |
| 消息表 | 不再保存租户和知识库字段，通过会话表关联；删除会话时消息自动删除 |

与现状相比的变化：

- 会话列表从"同租户成员共用"变为"每人只看自己的"；
- 现有历史对话随消息表重建而清空，不做数据补充（D4）。

### 1.3 接口

| 方法与路径 | 请求 | 成功 | 失败 |
|---|---|---|---|
| `PATCH /kb/{kb_id}/sessions/{session_id}` | `{"title": "新标题"}` | 200 `{"session_id", "title", "custom_title": true}` | 422 标题长度不合法；400 标题为空白；404 会话不存在 |
| `DELETE /kb/{kb_id}/sessions/{session_id}` | 无 | 204 | 404 会话不存在 |

- 权限沿用 `tenant_workspace`，并在此基础上按当前用户过滤；会话不属于当前用户时按不存在处理（404）；
- "会话不存在" = 会话表里没有这个会话；
- 改名 = 更新 `title` 并把 `title_custom` 置为真；
- 删除 = 删除会话行，消息随之自动删除；
- 现有两个只读接口同步调整：会话列表只返回本人的会话，并增加 `custom_title`；读取历史消息时校验会话属于本人。

### 1.4 前端改动点

位置：[Chat.vue](../../src/web/src/views/Chat.vue)、[chat.ts](../../src/web/src/api/chat.ts)。

| 改动 | 说明 |
|---|---|
| 会话项加 ✎ / ✕ 按钮 | 仅对已有 `session_id` 的会话显示 |
| 行内编辑 | 复用摘录收藏夹（ExcerptVault）的重命名样式 |
| 删除确认 | 复用全局 AppDialog |
| 自动标题判断 | 现逻辑是"标题为『新会话』时用首个问题替换"，改为"且 `custom_title` 为假"；刷新后以服务端返回的标题为准 |
| 流式生成中删除 | 先中止请求，再调删除接口 |

### 1.5 边界场景

| 场景 | 处理 |
|---|---|
| 被删会话生成过摘录 | 摘录保留（D5）。摘录详情的来源标注改为两种显示：会话还在时显示会话标题，已删除时显示"来源会话已删除" |
| 同一租户的其他成员 | 看不到彼此的会话，改名和删除都按不存在处理 |
| 提问时带了一个不存在的 `session_id` | 拒绝并返回 404，不再悄悄新建消息 |
| 重复改名 | 覆盖；改名不改变会话在列表中的排序 |
| 摘录的创建与回读 | 同样只允许读取本人的会话消息 |

---

## §2 知识图谱

### 2.1 目标

把原型里的图谱页做成真实页面：打开当前知识库就能看到主要实体及其关系，能搜索、能逐层展开、能看详情，并接收来自问答页的"在图谱中查看"跳转。

### 2.2 原型与真实数据的差距

| 项 | 原型 | 真实引擎 | 设计对策 |
|---|---|---|---|
| 节点数 | 十几个写死的演示节点 | 最大库 2773 个实体、3373 条关系 | 总览限量 + 按需展开（§2.2.1） |
| 关系类型 | 每条边有 `type` | 边没有类型字段，只有 `keywords` | 关系类型 = `keywords` |
| 实体类型 | 固定几种，颜色写死 | 44 种，且随数据变化 | 按类型名自动分配颜色，图例动态生成 |
| 搜索 | 在内存里过滤演示数据 | 引擎自带 `search_labels`（精确 > 前缀 > 包含） | 走后端搜索接口 |
| 来源文档 | 写死 | 节点与边自带 `file_path` | 直接展示 |
| 入口 | 知识库卡片上的「图谱」链接 | 前端导航只有文档管理、智能问答 | 左侧导航增加「知识图谱」 |

#### 2.2.1 规模策略（D3）

```mermaid
graph LR
    A["打开页面<br/>加载关联度最高的 50 个实体"] --> B["顶部提示：已显示 50 / 共 2773"]
    B --> C["点节点 → 加载它 1~2 层内的邻居并合并进画面"]
    B --> D["搜索面板 → 按名称找实体 → 定位并展开"]
```

- 总览量 50 可调（接口参数，范围 20–1000）；
- 画面上同时存在的节点超过 300 时提示"请缩小范围"，不再继续合并。

### 2.3 接口

新建 [routers/graph.py](../../src/app/routers/)（前缀 `/kb`）和 `services/graph_service.py`。三个接口都只读、不调用大模型、不计配额，权限沿用 `tenant_workspace`。

| 方法与路径 | 参数 | 用途 |
|---|---|---|
| `GET /kb/{kb_id}/graph/overview` | `limit`（默认 50，范围 20–1000） | 总览：按关联度排序取前 N 个实体及它们之间的关系 |
| `GET /kb/{kb_id}/graph/expand` | `label`（实体名）、`depth`（1 或 2，默认 1）、`limit`（默认 100） | 展开某个实体的邻居子图 |
| `GET /kb/{kb_id}/graph/search` | `q`、`limit`（默认 20） | 实体名称模糊搜索，只返回名称列表 |

统一返回结构：

```json
{
  "nodes": [{"id": "限流", "entity_type": "concept", "description": "…", "file_path": "a.md", "degree": 12}],
  "edges": [{"src": "限流", "tgt": "配额", "keywords": "属于", "description": "…", "weight": 8, "file_path": "a.md"}],
  "total_nodes": 2773,
  "total_edges": 3373,
  "is_truncated": true
}
```

实现要点：

- 总览与展开直接调用引擎图存储的 `get_knowledge_graph`（`"*"` 或指定实体名），搜索调用 `search_labels`，都在 `lightrag/kg/pgtable_impl.py`；
- `total_nodes` / `total_edges` 用一条按 workspace 过滤的计数 SQL；
- 实体名走查询参数而不放进路径（名称里可能有 `/`、`#` 等字符）；
- 知识库为空时返回空数组，页面显示空态。

### 2.4 页面设计

| 区域 | 内容 |
|---|---|
| 左侧导航 | 新增「知识图谱」，位于智能问答之后；路由 `/kb/:kbId/graph` |
| 画布 | 沿用原型：拖拽平移、滚轮缩放、点节点看详情、点连线看关系、双击复位、节点可拖动 |
| 工具栏 | 搜索、主题切换（神经元网络 / 宇宙星空）、放大、缩小、重置 |
| 图例 | 实体类型勾选筛选，按当前数据动态生成 |
| 搜索面板 | 输入即搜 → 点结果定位到该实体并展开邻居；可选层级后查看多级关联路径 |
| 详情面板 | 实体：名称、类型、关联数、描述、来源文档、关联关系列表；关系：路径、关键词、说明、来源文档、两端实体 |
| 截断提示 | 顶部一行"已显示 N / 共 M 个实体，点击节点或搜索可查看更多" |

与原型的取舍：CSV 导出本期不做；"关系类型"下拉改为按关键词筛选。

**来自问答页的跳转**：溯源面板点「在图谱中查看」→ `/kb/:kbId/graph?focus=实体名` → 页面加载后搜索该实体、展开一层邻居并居中高亮。引擎的实体名与图谱节点名是同一个字段，可以直接对应。**跳转期间图谱页底部显示「← 返回问答」胶囊（携带溯源上下文），点击返回问答页并还原来源面板（面板重开 + 条目定位 + 锚点高亮），形成双向连贯体验**。

### 2.4.1 走查增强（2026-12-14 用户反馈两轮，已实现并同步原型）

| # | 增强 | 定稿交互 |
|---|---|---|
| 1 | 实体类型**泛化**中文固化 | 类型是跨书本共用的一套粗枚举：43 种引擎细值（如 neurotransmitter/meditationpractice）归入 概念/人物/组织/地点/事件/方法/数据/内容/人造物/自然物/生物/健康/制度/行业/程序/娱乐 等大类，共享 `utils/entityTypes.ts`（图谱图例/详情与溯源面板同源）；UNKNOWN 与未收录新值一律「其他」，不猜译 |
| 2 | 展开层级 = 动态筛选器 | 工具栏「1/2/3 层」默认 3 层；切换时对**画布现有节点**按最近展开原点 BFS 重筛（超层节点与关联边即时隐藏/恢复），与图例类型筛选叠加；换原点重算，重置视图回到总览基线；每次新增展开仍有 120 节点接口上限与画布 300 上限收敛 |
| 3 | 双主题视觉严格对标原型 | 神经元主题：移植 BRAIN_CTRLS 大脑轮廓（径向渐变脑体 + 发光描边，锚定节点云质心、按画布自适应收放）+ 皮层密/内核疏装饰神经元 + 胞体辉光；宇宙星空：三层视差星场/类型簇质心星云/流星/十字星芒参数逐项对齐原型。取舍：保留单一力导向布局（不恢复双构图坐标插值），>150 节点时辉光降级为精灵缓存保 60fps |
| 4 | 长描述收起 | 详情面板（实体描述/关系说明）超过 120 字默认 5 行截断 + 「查看更多/收起」行内展开；切换选中项自动复位。选行内展开而非弹窗：保持画布上下文不被遮挡 |

### 2.5 渲染方案（D2：移植原型）

| 方案 | 做法 | 优点 | 代价 |
|---|---|---|---|
| 甲：移植原型 | 把原型的 Canvas 绘制、力导向布局、鼠标拾取改写为 Vue 组件 | 不加依赖；保留已认可的双主题视觉 | 标签避让、性能调优要自己写；节点数百个内流畅 |
| 乙：引入图可视化库 | 新增一个前端依赖 | 交互成熟，上千节点流畅 | 包体积增加；双主题视觉需要重做 |

展开节点时的布局：新节点放在所点节点附近，只对受影响区域重新计算位置，已有节点不大幅移动。

### 2.6 边界场景

| 场景 | 处理 |
|---|---|
| 知识库没有任何文档 | 空态："上传文档后，这里会展示知识图谱" |
| 更换过 embedding 模型的旧库 | 引擎实例创建会失败，返回现有的明确报错，页面提示 |
| 实体名重复点击展开 | 已在画面中的节点不重复加载 |
| 实体名含特殊字符 | 前端 encodeURIComponent，后端按原文匹配 |

---

## §3 回答溯源

### 3.1 定位

只回答"这次回答依据了哪些材料"：原文片段（chunk）、实体、关系。不做逐句对应。

### 3.2 查询流程（两段式）

```mermaid
sequenceDiagram
    participant R as 路由 query.py
    participant S as query_service
    participant E as LightRAG
    participant D as 数据库
    R->>E: 第一段：只检索不生成（aquery_data）
    E-->>S: 原文片段 / 实体 / 关系 / 关键词
    R->>D: 保存用户提问
    R-->>R: 推送 citations 事件（检索到的材料）
    R->>E: 第二段：带预置关键词生成回答（aquery）
    loop 逐段推送
        E-->>R: 文本片段
        R-->>R: 推送 token 事件
    end
    R->>D: 保存回答 + 材料快照
```

- 第一段检索时引擎会调用一次关键词抽取；第二段把这次的关键词直接带上，引擎就跳过抽取，**不多调用大模型**；
- 两段使用同一组查询参数（检索模式、数量档位、预算）；
- 代价是检索执行两次，预计首个字晚 1–2 秒出现，Stage 4 实测确认。

### 3.3 数据与接口

**migration `010_citations.sql`**：`conversation_message` 增加 `citations JSONB`，可空，只有 AI 回复携带。

**citations 结构**（推送事件与落库快照相同）：

```json
{
  "chunks": [{"chunk_id": "…", "file_path": "a.md", "headings": "标题", "snippet": "原文片段，最多 600 字"}],
  "entities": [{"entity_name": "限流", "entity_type": "concept", "description": "最多 400 字", "source_id": "chunk:…"}],
  "relationships": [{"src": "限流", "tgt": "配额", "keywords": "属于", "description": "最多 400 字", "source_id": "chunk:…"}]
}
```

**SSE 新增事件**：`citations`，在 `meta` 之后、第一个 `token` 之前推送。

**历史消息接口**：`GET /kb/{kb_id}/sessions/{session_id}/messages` 的每条 AI 回复增加 `citations` 字段。

### 3.4 后端改动点

| 位置 | 改动 |
|---|---|
| `services/query_service.py` | 新增两段式查询：先取材料并整理成 citations，再带关键词生成；保存消息时带上 citations |
| `routers/query.py` | 推送 `citations` 事件；正常结束、客户端断开、出错三处保存回答时都带上材料快照 |
| `repos/conversation_repo.py` | 保存与读取支持 `citations` 列 |
| 历史消息接口 | 返回 `citations` |

快照必须与回答正文同一次保存，避免"正文有了、依据没有"。

### 3.5 前端交互（D1：完整版 → v4 收纳式，2026-12-14 依用户反馈定稿）

> v3（锚点+证据带+浮卡）实测发现：来源很多时锚点与胶囊带会造成注意力分散，体感不好。v4 改为"焦点在内容本身"——来源默认收起，深浏览在右侧来源面板完成。原型已实现（mvp3-prototype.html）。

| 层 | 交互 |
|---|---|
| 正文锚点 | 保留但**极淡**：默认仅 8% 品牌色底纹（无下划线），hover 浮出虚线下划线 + 一行轻提示（名称 + 类型 + "点击查看依据"）；**点击打开来源面板并定位对应条目**（锚点从"标示"升级为"导航"）。确定性字符串匹配（实体名，零模型依赖），未命中就无锚点 |
| 来源收纳 | 回答末尾**仅一枚**「📎 依据来源 · n 文档 · n 实体 · n 关系」chip，是全部来源的唯一入口；原 📎 引用 chips 移除（并入面板"文档"组），原多胶囊证据带取消 |
| 来源面板 | 聊天区右缘滑入（340px，正文自动右移避让）：「文档 / 实体 / 关系」三组 tab + 计数；条目行内展开（描述 + 来源片段，片段 3 行截断可展开）；实体/关系条目带「在图谱中查看」；关闭方式：×、Esc、切换会话/消息 |
| 锚点↔面板联动 | 点锚点 → 面板打开、对应条目滚动定位 + 高亮脉冲、锚点转实线下划线（.on）标示"当前查看中" |
| 面板↔图谱往返 | 面板点「在图谱中查看」→ 跳图谱定位节点，**图谱底部出现「← 返回问答 · 查看「X」的依据」胶囊**；点胶囊回到问答页并**还原面板状态**（重开面板 + 定位刚才的条目 + 锚点恢复高亮），可来回往返；胶囊 × 或重置原型结束联动，直接从导航进图谱不出现 |

- 历史消息回放：按保存的材料快照重新匹配锚点并生成收纳 chip，效果与实时一致；
- 打开动机收敛为两个：轻（hover 锚点看一眼是什么）与深（chip/锚点点击进面板）。

### 3.6 降级与边界

| 场景 | 表现 |
|---|---|
| 直答模式、命中回答缓存 | 没有材料：无锚点、无来源 chip，面板整体不出现，不报错 |
| 快速回答模式（纯向量） | 面板只有"文档"组（原文片段），实体/关系组显示空态 |
| 回答是要点或简短格式、正文没有实体名 | 无锚点，来源 chip 仍在 |
| 依据的原文片段不在本次结果中 | 条目展开处提示"来源片段不在本次检索结果中" |

### 3.7 实施时要注意的点（上一轮实现踩过的坑）

| 坑 | 对策 |
|---|---|
| 路由调用的是服务层包装，不是仓储 | 改保存消息的参数时，服务层与仓储层同步修改 |
| asyncpg 读 JSONB 得到的是字符串 | 历史接口返回前做一次 JSON 解析 |
| 关键词预置漏了不会报错，只是多调用一次大模型 | 集成测试断言关键词已预置 |
| 引擎返回的既有字典也有对象 | 读取统一用兼容函数 |

---

## 附：改动文件清单

| 功能 | 后端 | 前端 |
|---|---|---|
| 会话管理 | migration 009（会话表 + 消息表重建）、conversation_repo.py、query_service.py（首次提问创建会话、自动标题）、routers/query.py、routers/excerpts.py（来源会话标题） | Chat.vue、api/chat.ts、ExcerptVault.vue（来源标注） |
| 知识图谱 | 新增 routers/graph.py、services/graph_service.py、main.py 注册路由 | 新增 views/Graph.vue、导航入口、router/index.ts |
| 回答溯源 | migration 010、query_service.py、routers/query.py、conversation_repo.py | Chat.vue、新增来源面板组件（SrcPanel）、锚点轻量标记 + 来源收纳 chip（utils/markdown.ts） |
