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

（2026-12-15 Stage 5 执行后回填）

### 注册 API 形态

- 探测：`'modelContext' in document` 为假 → 一条 `console.debug` 后静默 return（无请求、无 UI 变化）；支持但注册 API 不可识别时同样 debug 跳过；
- 注册优先级（容错链，全部 try/catch）：`registerContext({ tools })` → 失败/不存在时逐工具 `registerTool(tool)` / `addTool(tool)`；`dispose` 未调用（宿主无此约定，页面生命周期即注册生命周期）；
- 工具对象：`{ name, description, inputSchema, annotations: { readOnlyHint: true }, execute(args) => Promise<string> }`；`execute` 以 Agent 可读文本返回一切结果（含错误），不向宿主抛未捕获异常；
- 幂等：模块级 `registered` flag，重复调用 `initWebMCP()` 零副作用（实测 ×5 调用 registerContext 恒 1 次）；
- 类型：`document.modelContext` 用局部 `interface ModelContextHost / ModelContextTool` 声明（不改全局 Document 类型）；工具数组导出为 `webMcpTools` 供静态契约检查。

### 聚合 helper 形态

- 复用 `chatApi.stream()`（不改其行为），`aggregateAnswer(kbId, query)` 内聚：`onToken` 拼正文、`onCitations` 收集 `chunks[].file_path`（去重保序）、`onDone` 置收尾标记、`onError` 存流中错误文案；`ReadableStream` 行缓冲（空行分块 + 半块留待拼接）由 chat.ts 既有逻辑承担，citations 事件不丢；
- 请求参数显式 `{ mode: 'mix' }`（与后端缺省一致），锁死"检索+回答"语义避免直答无引用；`sessionId` 传 null（每次工具调用独立会话，不带多轮上下文）；
- `composeAnswer(result, kind)`：search_kb = 正文截断 600 字摘要 + 引用清单（引导调 query_kb 看全文）；query_kb = 完整正文 + 引用；均含"共 N 条引用"计数（无 citations 事件即"共 0 条引用"，提示可能为直答/缓存命中）；`!finished` 或流中 error → 追加"回答生成中断"说明并保留已聚合部分；
- 错误转换 `errorText()`：401/UNAUTHORIZED → "登录已过期，请在页面重新登录…"；429/RATE_LIMITED → 转述 RATE_LIMITED + 等待提示；其余透传后端 message + code；全部作为工具结果文本返回。

### 契约静态检查（node 一次性脚本，/tmp/webmcp-check/check.mjs，不入仓库）

- 方法：vite 8 无 esbuild，用仓库自带 rolldown 把真实 `webmcp.ts` 打包（api/stores 桩化、errors 用同构桩共享 ApiError 实例），node 内动态 import 双实例（?case=degraded / ?case=supported）断言 54 项全过：三工具名集合恰 3 个且无写/删除语义名（D6）、readOnlyHint 全 true、description ≥20 且含 list_knowledge_bases 引导、schema type/properties/required/属性 type 齐全可 JSON 序列化、降级仅一条 debug、幂等、handler 冒烟（未登录文本 / 多库引导 / 唯一库自动取用 + 聚合 / 引用去重计数 / search 摘要 vs query 全文 / 中断与流中 error 保留已聚合部分 / 429 / 401 / 未知错误）。

### 模拟宿主走查

- 已执行：本机 8000/5173 被占用 → 后端起 8001（`CORS_ORIGINS=http://localhost:5173,http://localhost:5174`）+ vite dev 起 5174（`VITE_API_BASE_URL=http://localhost:8001 --bypass-lock`，vite 8 单实例锁需该旗标）；`curl /src/webmcp.ts` 经 vite 返回 200 且转换产物含全部关键符号；CORS 预检（Origin 5174 → 8001 OPTIONS /kb）200 且 `Access-Control-Allow-Origin: http://localhost:5174`；未登录真实后端 `GET /kb` 返回 401（与 handler 401 分支吻合）；测后进程已 kill，端口已释放；
- **留给主窗口补做**（浏览器 MCP SSRF 守卫拦截 localhost/private 网段，需以 `OBSCURA_ALLOW_PRIVATE_NETWORK=1` 重启 Obscura 后执行）：真实浏览器注入 `document.modelContext` mock（registerContext 捕获工具列表，测毕 delete 清理）→ 刷新/re-import `/src/webmcp.ts?v=1` 调 `initWebMCP()` → 断言 3 工具注册 → 登录态下 `list_knowledge_bases` 返回真实库列表、`query_kb` 返回聚合全文 + 引用计数 → 路由切换（chat ↔ graph ↔ 首页）幂等回归。登录态账号需页面已有登录或真实注册（验证码走真实邮件通道，本次未创建账号）。

### 上线后审计复测（2026-12-15）

`npx ax@0.20 webmcp-audit http://localhost:5173` 首测 94/A（Trust 72）：唯一 warning `injection-surface`——"2 of 3 tools carry instruction-shaped text in their own metadata"，判定依据是 description 提及其他工具名并指示 Agent 参照（`search_kb`/`query_kb` 的"参考 list_knowledge_bases 的返回值确定 kb_id"）。整改两处：

1. **工具元数据去命令式**：3 个 description + kb_id 参数描述改纯事实陈述句（只描述自身行为事实，如"kb_id 缺省且账号存在多个知识库时，返回账号的知识库清单及各库 kb_id"），不提任何工具名；工具间引导语义保留在 handler 运行结果文本（`resolveKbId` 的引导文本、"无法确定目标知识库"提示——运行结果不是元数据注入面）。行为描述与实现核对过：非法 kb_id 透传后端 404（不返回清单），故参数描述只覆盖缺省路径。
2. **vite dev `/openapi.json` 假 200**：带扩展名的 `/openapi.json` 被 `isViteInternal` 正则放行 → vite 找不到文件 → spa fallback 回 HTML 假 200（audit 发现）。`vite.config.ts` 加 `BACKEND_DOCS_FILES` 白名单 + proxy 到后端，dev 所见即 prod 真实产物（实测 5173 返回 `server: uvicorn` + 真实 JSON）。

复测 **100/A+（trust/tool-quality/task-completion/shared-experience 全 100，零 warning）**；`npm run build` 终验通过。注：`imperativeToolCount: 3` 为统计字段不参与扣分；规范沉淀在 `webmcp.ts` 模块头注释（description 一律事实陈述句）。

### 偏差点

- `list_knowledge_bases` 的"文档数"契约：kb 列表接口无文档数字段，handler 对每个库并行调 `documentsApi.list`（只读 GET）补齐，取数失败降级显示"未知"不阻断列表——超出蓝本"只复用 kb.ts"字面范围，属只读复用 documents.ts，未改任何共享层；
- 429 的 `retry_after` 未透传：后端 retry_after 只在响应头（Retry-After），前端 `ApiError` 不解析响应头，故只转述 RATE_LIMITED 语义 + 通用等待提示（与蓝本"若已解析则透传"的条件一致——未解析则不透传）；
- search_kb 的"回答摘要"实现为纯前端正文截断（600 字 + 引导调 query_kb），无独立检索摘要接口；
- vite 8.4.2 环境差异：无 esbuild（改用 rolldown 打包做静态检查）、多 dev 实例需 `--bypass-lock`，均为环境事实而非代码偏差。
