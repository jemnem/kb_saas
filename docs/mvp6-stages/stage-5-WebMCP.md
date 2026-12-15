# Stage 5 — WebMCP：前端 document.modelContext 注册只读工具

> 拆自《MVP6规划.md》§3 Stage 5 行。决策依据：D1（WebMCP 纳入为独立 Stage 5——Ora Usability 必查项 + 纯前端低成本 + **无风险降级**）、D6（**只注册只读工具，写操作不进浏览器内 Agent**）。纯前端增量，不支持的浏览器零影响。

## 目标

让浏览器内 Agent（ChatGPT 桌面端等支持 `document.modelContext` 的宿主）发现并调用 kb-saas 页面能力：注册 3 个只读工具 `search_kb` / `list_knowledge_bases` / `query_kb`，带 `readOnlyHint: true` 注解与合法 JSON Schema，handler 调现有前端 api。**浏览器不支持时静默跳过（零影响）**。

## 前置知识

- **WebMCP 形态**：宿主浏览器/内嵌 webview 在 `document` 上暴露 `modelContext` 对象，页面通过其注册 API 声明工具（name / description / inputSchema / annotations / execute handler）；Agent 侧发现工具后调用 handler、拿返回文本。注册 API 的精确签名以宿主实现为准——本 stage 把全部适配收敛到一个文件，宿主 API 变化时只改一处；
- **feature detection**：`'modelContext' in document`——为假时静默跳过（不报错、不 toast、不埋边界分支），这是 D1 评估"无风险降级"的实现要求；
- **现有 api 层**：`src/web/src/api/` 下 `kb.ts`（列库）、`chat.ts`（SSE 问答）、`client.ts`（带 JWT 的 fetch 客户端）——handler 直接复用，**不新增后端接口**；
- **SSE 聚合**：现有问答出口只有 SSE；`search_kb` / `query_kb` 的 handler 需要消费 SSE 流并聚合为完整文本返回给 Agent（Agent 期望一次调用拿到完整结果）。Stage 6 异步 job 上线后可切换为"提交 + 轮询"实现——不是硬依赖，两形态都可交付；
- **鉴权**：工具 handler 运行时用现有登录态（内存 JWT）；未登录调用返回引导性错误文本，不做静默失败。

## 任务清单（checkbox）

- [ ] 新建 `src/web/src/webmcp.ts`（全部适配逻辑唯一收口）：
  - `initWebMCP()`：feature detection → 不支持时 `console.debug` 一条后静默 return（**不抛错、不弹提示**）；
  - 支持时通过 `document.modelContext` 注册 3 个工具（注册 API 形态按宿主实测对齐，如 `registerContext({tools:[...]})`）；
  - 注册幂等守卫：全局 flag 防热更新 / 路由切换导致重复注册；
- [ ] 工具定义（均为**只读**）：

| 工具 | readOnlyHint | inputSchema | handler 行为 |
|---|---|---|---|
| `list_knowledge_bases` | true | `{type:"object", properties:{}, required:[]}` | 调 `kb.ts` 列表 → 返回 `kb_id + 名称 + 文档数` 的紧凑文本/JSON 列表；未登录 → 引导先登录 |
| `search_kb` | true | `{type:"object", properties:{kb_id:{type:"string"}, query:{type:"string"}}, required:["query"]}` | 调问答 api（mode=mix 语义：检索+回答摘要），聚合 SSE 全文后返回"回答 + 引用来源列表（file_path 清单）" |
| `query_kb` | true | 同上 schema | 调问答 api，聚合 SSE 全文返回完整回答与引用（与 search_kb 的差别仅在返回组织：完整问答 vs 检索摘要） |

  - 每个工具 description ≥ 20 字符、写清"做什么 + 需要 kb_id 时先调 list_knowledge_bases"；
  - handler 未登录时返回错误文本（"用户未登录，请先在页面登录后再使用本工具"）；
  - kb_id 缺省时：无多个 KB 则自动取唯一库；多库无 kb_id → 返回"请先调用 list_knowledge_bases 获取 kb_id"引导文本；
- [ ] SSE 聚合实现：复用 `chat.ts` 的请求入口（或抽一个只读聚合 helper），`ReadableStream` 逐块解析 SSE 事件：token 事件拼接正文、citations 事件收集引用、end/`[DONE]` 收尾；中断/异常返回已聚合部分 + 错误说明文本（Agent 可读），不抛未捕获异常；
- [ ] 注册时机：`main.ts` 应用启动后调用 `initWebMCP()`；handler 运行时检查登录态（不在注册时锁死登录状态——登录态会变）；
- [ ] `src/main.ts`：一行接线（唯一改动点）。

## 涉及文件

| 文件 | 动作 |
|---|---|
| `src/web/src/webmcp.ts` | 新建（全部注册与 handler） |
| `src/web/src/main.ts` | 启动接线（一行） |
| `src/web/src/api/kb.ts`、`api/chat.ts` | 只复用不改（若需抽 SSE 聚合 helper，从 chat.ts 现有消费逻辑提取，不改变其行为） |

**后端零改动**；不注册任何写/删除工具（D6）。

## 接口 / 行为契约

### 注册契约
| 项 | 契约 |
|---|---|
| 探测 | `'modelContext' in document`；为假 → 静默跳过（D1"无风险降级"） |
| 注解 | 三工具一律 `readOnlyHint: true` |
| Schema | JSON Schema Draft 合法：type/properties/required 齐全，无裸类型引用 |
| 幂等 | 重复调用 `initWebMCP()` 不产生重复注册 |
| 降级 | 不支持宿主上：无任何新增网络请求、无 UI 变化、无控制台报错（仅一条 debug 日志） |

### handler 返回契约（Agent 可读文本）
| 场景 | 返回 |
|---|---|
| 未登录 | 引导登录文本（工具结果，非异常） |
| 有唯一 KB 且未传 kb_id | 自动使用该库执行 |
| 多 KB 未传 kb_id | "请先调用 list_knowledge_bases"引导文本 |
| 正常路径 | search_kb：回答摘要 + 引用文件清单；query_kb：完整回答 + 引用；均含"共 N 条引用"计数 |
| SSE 中途断开 | 已聚合部分 + "回答生成中断"说明文本 |
| 配额/限流 429 | 转述 `RATE_LIMITED` 语义与等待提示（Stage 2 头族在前端 errors 工具若已解析则透传 retry_after） |

## 测试计划

- **schema 合法性静态检查**：新增轻量断言（node 脚本或 vitest，若项目无前端测试设施则以一次性 node -e 脚本执行）：三工具的 inputSchema 可被 JSON Schema 校验器接受、readOnlyHint 均为 true、description 长度 ≥ 20；
- **降级路径**：普通 Chrome（无 modelContext）打开站点：控制台仅一条 debug、无报错，全功能走查无影响（登录 → 建库 → 问答回归）；
- **模拟宿主走查**：devtools 注入 `document.modelContext` mock（含 registerContext 捕获工具列表）→ 刷新后断言 3 个工具注册成功 → 手动调 handler（登录态）：list 返回真实库列表、query_kb 返回聚合全文 + 引用计数；未登录态调 handler 返回引导文本；
- **幂等**：mock 宿主下反复路由切换（chat ↔ graph ↔ 首页），registerContext 调用次数恒为 1；
- 只读断言：注册的工具名集合恰好 3 个，无任何写/删除语义名称（D6 回归锁）。

## 验收标准

- 支持宿主中三工具可被发现并真实返回数据（模拟宿主走查通过；真实 ChatGPT 桌面端实测作为 Stage 7 走查可选加分项）；
- 不支持宿主零影响（无报错、无请求、无 UI 变化）；
- 三个工具全部 readOnlyHint=true，无写工具（D6）；
- 既有前端功能走查不受影响（规划 §4 回归项）。

## 踩坑预留

- **宿主 API 形态多变**：`registerContext` 的确切签名（返回值、是否需要 dispose）各宿主实现可能不同——全部适配锁在 `webmcp.ts` 一个文件里，实装时以当时宿主文档/实测为准，文档不锁死签名；
- **别在注册时检查登录态**：注册发生在应用启动，用户可能未登录；鉴权放到 handler 执行时（登录态是运行时事实）；
- SSE 聚合要处理事件边界：一次 chunk 可能截断半条 `event:`/`data:` 行，按行缓冲后再解析，否则 citations 事件会丢；
- JWT 在内存中会过期：handler 调 api 遇 401 时返回"登录已过期，请在页面重新登录"引导文本，而不是让 Agent 拿到裸 401 JSON；
- mock 测试注入的 `modelContext` 要可清理（delete document.modelContext），否则污染后续走查；
- 不要为 WebMCP 新增后端端点或改 api/client.ts 行为——它是纯前端消费层，改共享层会把不支持的浏览器也拖下水；
- `console.debug` 而非 `console.warn`：宿主不支持的提示不属于用户可感知问题，warn 会污染真实用户控制台。

## 实现记录

（空——执行本 stage 后回填：宿主 API 实测签名、聚合 helper 最终形态、模拟宿主走查输出）
