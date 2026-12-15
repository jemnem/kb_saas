# Stage 4 — MCP Server：官方 Python SDK，Streamable HTTP 同进程挂载 /mcp，首批 4 工具

> 拆自《MVP6规划.md》§3 Stage 4 行。决策依据：D7（**同进程挂载现有 FastAPI `/mcp` 路径，不独立建服务**；Streamable HTTP 用 **stateless 模式**——无会话亲和，为多节点扩容留路）、D3（首批 4 工具：列库 / 列文档 / 问答 / 上传；kb_query 取**非流式完整答案+引用**，服务端聚合不走 SSE）、D6（HITL 分级 + **双保险：首批不暴露任何删除工具**；上传工具描述标注"消耗入库额度"）、D2（PAT 鉴权，scope 贯通工具层）、D10（配额规则校验收口在服务层，MCP 层不另设规则）。

## 目标

让 Claude Desktop / Cursor 等桌面 Agent 原生挂载 kb-saas：`/mcp` 路径提供 MCP Streamable HTTP 传输，暴露 4 个工具，PAT 鉴权 + scope 贯通 + 同一套配额限流，server identity + instructions + 工具 annotations 齐备。**不含任何删除工具（D6 双保险）**。

## 前置知识

- **官方 Python SDK**：PyPI 包名 `mcp`（modelcontextprotocol/python-sdk），提供 `FastMCP` 高层接口；`FastMCP(name=..., instructions=..., stateless_http=True)` + `mcp.streamable_http_app()` 返回一个 ASGI 子应用，用 FastAPI 的 `app.mount("/mcp", ...)` 挂载——D7 的"同进程"即此形态，不新建端口/服务/进程；
- **挂载的生命周期坑（本 stage 最大坑）**：Starlette `mount` **不会运行子 app 的 lifespan**——Streamable HTTP 的 session manager 需要 `async with` / task group 启动，必须在主 `lifespan` 里手动拉起与关闭（启动段启动 session manager，关闭段逆序释放）；
- **鉴权形态**：MCP 客户端在 HTTP 层带 `Authorization: Bearer kb_...`（PAT）。FastMCP 的 Depends 体系与 FastAPI 不同，工具函数拿不到 FastAPI 依赖——用**中间件 + contextvar**：对 `/mcp` 路径验 PAT（复用 Stage 3 的哈希查行 + 实时回库用户链），把 `user_id/tenant_id/auth_scope` 存 contextvar，工具函数读取；未授权在 HTTP 层直接 401 + `WWW-Authenticate: Bearer`（MCP 规范的 challenge 形态）；
- **配额/限流复用**：工具内部直接调 `ratelimit.enforce_rate_limit` + `quota_service.check_and_consume`（kind 与 REST 同源：query/upload），`RATE_LIMITED` 错误头族语义经工具结果转述（Stage 2 已固化 code）；
- **kb_query 非流式**：现有 `query_service` 是 SSE 生成器；MCP 走非流式聚合（D3）——复用两段式管线（citations + 生成器聚合全量文本），落库行为与 Web 路径一致（user + assistant 完整消息 + citations 快照），会话历史两边互通；
- **pip 依赖**：`mcp` 加入 `requirements.txt`；安装环境是 conda env `kb-saas`（`/Users/jeminem/miniconda3/envs/kb-saas`）。注意 requirements.txt 头部既有约束——lightrag 只装 core 不装 `[api]`（自带 Web 服务与自建 FastAPI 冲突），`mcp` 与其无依赖冲突，可安全共存。

## 任务清单（checkbox）

### 依赖与挂载
- [ ] `requirements.txt` 增加：`mcp>=1.9,<2.0.0`（带注释"官方 MCP Python SDK，Stage 4 /mcp"；安装：`pip install mcp`，conda env kb-saas；实际锁定版本以安装当刻最新 1.x 为准，`requirements.lock.txt` 同步）；
- [ ] 新建 `src/app/mcp_server.py`：构建 `FastMCP(name="kb-saas", version=..., instructions=...)`，`stateless_http=True`（D7）；`instructions` 写明：这是多租户知识库服务、推荐调用顺序（先 kb_list_kbs → kb_list_documents → kb_query）、kb_upload_document 消耗入库额度、**服务有意不提供删除类工具（数据安全）**；
- [ ] `main.py`：`app.mount("/mcp", mcp.streamable_http_app())`；lifespan 启动段启动 session manager、关闭段逆序关闭（顺序：淘汰任务 → session manager → 实例 → 连接池）。

### 鉴权与限流（HTTP 层）
- [ ] 中间件拦截 `/mcp` 路径：无 Authorization / 非 Bearer / 非 `kb_` 前缀 / 哈希不命中 / 已吊销 → **401 + `WWW-Authenticate: Bearer`** + 统一错误 JSON（`{code:"UNAUTHORIZED", message, requestId}`）；
- [ ] PAT 有效 → 复用 `get_user_with_tenant` 实时校验（用户已删 401、租户 suspended 403，语义同 Stage 3）→ contextvar 存 `user_id / tenant_id / auth_scope / key_id`；
- [ ] `last_used_at` 节流更新复用 Stage 3 逻辑；
- [ ] 日志：MCP 工具调用记录（工具名、user_id、耗时、requestId），明文与 key_hash 绝不落日志。

### 四个工具（全部带 annotations + 类型化 inputSchema + 描述 ≥20 字符）
- [ ] `kb_list_kbs`——annotations：`readOnlyHint=true`；scope：read_only 及以上；无必填参数；返回 `[{kb_id, name, document_count?, created_at}]`（走 kb_service，workspace/租户按 PAT 用户隐式收口）；
- [ ] `kb_list_documents`——annotations：`readOnlyHint=true`；scope：read_only；inputSchema `{kb_id: string(required)}`；返回 `[{doc_id, file_path, status, created_at}]`；kb 不存在/非本人租户 → 工具结果错误 404/403（语义同 REST）；
- [ ] `kb_query`——annotations：`readOnlyHint=true` + `untrustedContentHint=true`（答案内容源自用户文档，客户端应按不可信内容处理）；scope：read_only；inputSchema `{kb_id: string(required), query: string(required)}`（检索模式等进阶参数第一批不暴露，走默认配置）；非流式聚合返回 `{answer, citations, conversation_id}`；内部：enforce_rate_limit(query) → check_and_consume(query) → 会话创建 → 两段式生成聚合 → 消息落库；
- [ ] `kb_upload_document`——annotations：`readOnlyHint=false`（写工具，可逆所以无 destructiveHint）；**scope：仅 read_write**（只读 PAT 调用 → 工具结果错误 **403 INSUFFICIENT_SCOPE**）；inputSchema `{kb_id: string(required), filename: string(required), content_base64: string(required), content_type?: string}`；工具描述**必须含"消耗入库额度"字样**（D6）；内部：enforce_rate_limit(upload) → check_and_consume(upload) → doc_service 上传链路；
- [ ] 工具实现统一出口：业务异常（AppError）捕获 → MCP 工具结果 `isError=true`，content 文本为结构化 JSON `{"code": "...", "message": "...", "requestId": "..."}`（Agent 可程序化解析；`RATE_LIMITED` 时附 `retry_after` 数值）；
- [ ] **删除工具零暴露断言位**：测试断言 `tools/list` 恰好 4 个工具、名称不含 delete/remove（D6 双保险的回归锁）。

## 涉及文件

| 文件 | 动作 |
|---|---|
| `requirements.txt`（+ requirements.lock.txt） | 增 `mcp` |
| `src/app/mcp_server.py` | 新建（FastMCP 构建 + 4 工具 + contextvar + 工具层鉴权/配额） |
| `src/app/main.py` | mount /mcp + lifespan 拉起 session manager |
| `src/app/middleware/` | /mcp 鉴权中间件（或并入 mcp_server.py 内实现，二选一以 main.py 装配点唯一为准） |
| `src/app/services/query_service.py` | 非流式聚合入口（复用既有管线，不复制逻辑） |
| `tests/integration/test_mcp_server.py` | 新建 |

## 接口 / 行为契约

### 传输与端点
| 项 | 契约 |
|---|---|
| 路径 | `POST /mcp`（JSON-RPC：initialize / tools/list / tools/call）；GET SSE 流不开（stateless） |
| 传输 | Streamable HTTP，`stateless_http=True`（每请求独立，无 `Mcp-Session-Id` 亲和）——D7 |
| 鉴权 | `Authorization: Bearer kb_...`（PAT，Stage 3 签发）；缺失/无效 → 401 + `WWW-Authenticate: Bearer`；已登录但 scope 不足 → 工具层 403 |
| server identity | `name="kb-saas"` + `version`（取自 FastAPI 应用版本）+ `instructions`（见任务清单） |
| 配额限流 | 与 REST 同源同账本（PG 窗口表 + usage_counter），kind=query/upload；超限 → 工具结果错误 `{code:"RATE_LIMITED", retry_after}` |

### 工具矩阵
| 工具 | readOnlyHint | untrustedContentHint | scope | 消耗 |
|---|---|---|---|---|
| kb_list_kbs | true | — | read_only+ | 无 |
| kb_list_documents | true | — | read_only+ | 无 |
| kb_query | true | true | read_only+ | query 限流+日配额 |
| kb_upload_document | false | — | **read_write** | upload 限流+日配额 |

### 错误转述（工具结果 isError）
| 触发 | 内容 JSON |
|---|---|
| 未授权（HTTP 层） | 401 + WWW-Authenticate（不进工具层） |
| 只读 PAT 调 kb_upload_document | `{"code":"INSUFFICIENT_SCOPE","message":...,"requestId":...}` |
| kb 不存在 / 越权 | `{"code":"NOT_FOUND"/"FORBIDDEN",...}` |
| 限流/配额 | `{"code":"RATE_LIMITED","message":...,"retry_after":23,...}` |
| 模型调用失败 | `{"code":"MODEL_CALL_FAILED",...}` |

## 测试计划

`tests/integration/test_mcp_server.py`（用 mcp SDK 客户端 `ClientSession` + streamable HTTP 客户端，经 ASGI 传输打真实 app，无需外部进程）：
1. 握手：initialize 成功，serverInfo.name == "kb-saas"，instructions 非空；
2. `tools/list`：**恰好 4 个工具**；每个工具 description ≥ 20 字符；inputSchema 全类型化（required 齐全）；annotations 断言（kb_query 的 untrustedContentHint=true、kb_upload_document 的 readOnlyHint=false）；
3. 未带 Authorization 调 `POST /mcp` → 401 + `WWW-Authenticate` 头；垃圾 token → 401；已吊销 PAT → 401；
4. **只读 PAT 调 kb_upload_document → 工具错误 code=INSUFFICIENT_SCOPE**；读写 PAT → 上传成功（scope 贯通）；
5. kb_query：非流式返回 answer 非空 + citations 结构存在 + conversation 落库（user/assistant 消息完整，与 REST 会话互通——同 session 历史可见）；
6. 限流贯通：per_minute 压到 1 连调 kb_query → 第二次工具错误 code=RATE_LIMITED 且带 retry_after；
7. 越权：PAT A 调 B 的 kb_id → NOT_FOUND/FORBIDDEN；
8. **删除工具零暴露**：tools/list 名称断言（回归锁）；
9. REST 回归：既有全量 pytest 绿（挂载 /mcp 不影响既有路由与静态发现层）。

## 验收标准

- 上述 9 条 pytest 全绿；
- **Agent 实用验收**（规划 §4）：Claude Desktop 按开发者控制台配置片段挂载成功，`kb_query` 真实调用返回带引用答案（Stage 7 smoke 第 6 步复验）；
- stateless 验证：连续两个独立请求（无 session 头）均能完成 tools/list + tools/call；
- 配额语义一致：同一租户下 REST 问答与 MCP kb_query 共享同一日配额账本（配额打满后两边都 429/RATE_LIMITED）；
- 未暴露任何删除工具（测试锁 + instructions 明示"有意不提供"）。

## 踩坑预留

- **mount 不跑子 app lifespan**：session manager 不启动的症状是 /mcp 全部 502/卡死——必须在主 lifespan 显式启动/关闭，且关闭顺序逆序（先 session manager 后连接池）；
- `stateless_http=True` 需要较新 SDK（1.x 后期版本才稳定支持）；锁版本前先跑一次 tools/call 冒烟，发现参数命名差异（如 `stateless_http` 不存在）按安装当刻 SDK 文档对齐——**以实测为准，不猜 API**；
- 工具函数是 async 的才能直接调现有 asyncpg/服务层；`get_pool()` 是全局函数可直接用，别绕 app.state；
- contextvar 在 stateless 每请求生命周期内有效，**不要**在模块级缓存上一次请求的身份（测试并发下会串号）；
- MCP 协议错误与 HTTP 错误是两层：HTTP 401 只发生在传输层；工具执行失败必须走 `isError=true` 的正常返回（JSON-RPC 层仍是成功响应），把业务错误塞进协议错误会让客户端 UI 直接崩掉；
- `ToolAnnotations` 的字段以安装当刻 SDK 为准：若 SDK 尚无 `untrustedContentHint` 字段，升级 SDK 或以 extra 字段透传（SDK 模型一般允许 extra）——计划文档不锁死实现细节，验收以"客户端能读到该注解"为准；
- 上传走 base64：大文件会撑爆 JSON-RPC 报文——第一批不设文件大小上限变更（沿用 doc_service 既有校验），在工具描述里注明"适合中小文本/文档"，大文件引导走 REST；
- kb_query 非流式聚合是同步等待全量生成：桌面 Agent 默认工具超时约 60s，长文生成可能触顶——工具描述注明"通常 10~40s"，并在踩坑时评估给引擎层传更保守的 max_total_tokens；
- MCP 流量不进 CORS 体系（非浏览器），不要为 MCP Inspector 手动放宽 CORS；
- `/mcp` 不进 `/docs` schema（mount 的子 app 天然不生成 FastAPI spec），无需额外过滤——D9 的"内部端点过滤"预留由此自然满足。

## 实现记录

（2026-12-15 执行回填）

**SDK 锁定版本**：`mcp==1.30.0`（requirements.txt 约束 `mcp>=1.9,<2.0.0`，requirements.lock.txt 锁定 1.30.0；随装新增依赖 httpx-sse/jsonschema/pydantic-settings/referencing/rpds-py/sse-starlette 一并锁定）。以安装当刻 SDK 实测 API 为准的确认结果：`FastMCP(stateless_http=True, streamable_http_path="/")` 存在且生效；`ToolAnnotations` 无 `untrustedContentHint` 字段但 `model_config extra='allow'`，透传后客户端可读到（tools/list 实测）。

**lifespan 最终写法**（`src/app/main.py`）：启动段 `init_pool → registry → start_reaper → attach_registry → start_session_manager()`；关闭段严格逆序：`stop_reaper → stop_session_manager → close_all（实例）→ close_pool`。两处与蓝本的实现层偏差（实测踩坑，均有注释）：

1. **session manager 用 holder task 拉起**：anyio cancel scope 要求 enter/exit 同一 task，pytest 夹具 setup/teardown 跨 task 直接保存 context manager 会炸 "Attempted to exit cancel scope in a different task"——`start/stop_session_manager` 内部用 holder task（enter/exit 固定在 holder 内，start/stop 只发信号），main.py lifespan 与 conftest 夹具共用且幂等；
2. **registry 经 `attach_registry` 桥接到 MCP 子 app 的 state**：mount 后子 app 的 `Starlette.__call__` 会把 `scope["app"]` 覆盖为子 app，工具内 `ctx.request_context.request.app` 拿到的是 MCP 子 app 而非主 FastAPI——registry 由主 lifespan 创建释放、引用挂到子 app state（非模块级全局持有）。

**mount 形态**：`app.mount("/mcp", mcp.streamable_http_app())` + `streamable_http_path="/"`（子 app 收到剥离前缀的 "/"）。Starlette Mount 正则要求前缀后跟 "/"，POST /mcp 会 307 重定向到 /mcp/（HTTP 标准，SDK 客户端与主流客户端自动跟随，curl 需 `-L`）；307 在鉴权中间件之后发生，无 token 仍是 401。FastMCP 默认对 localhost host 自动开 DNS rebinding 保护（Host 白名单外 421），反向代理/公网域名下必拒——显式 `TransportSecuritySettings(enable_dns_rebinding_protection=False)`，传输层安全由 PAT Authorization 头承担。

**错误转述**：FastMCP 的 `Tool.run` 会把工具异常包装成 `ToolError("Error executing tool {name}: ...")`（content 非纯 JSON）——工具统一出口 `_tool_exit` 捕获 AppError 后**返回** `CallToolResult(content=[TextContent(JSON)], isError=True)`（SDK 对 CallToolResult 返回值原样透传，实测），isError=true 且 JSON-RPC 层为成功响应。

**工具返回形态**：kb_list_kbs/kb_list_documents 用 dict（`{"kbs": [...]}`/`{"documents": [...]}`）包数组返回——SDK 把 list 逐项拆成多个 content 块（空列表零块），dict 恒为单个 JSON 文本块，客户端解析形态稳定。

**pytest 数量**：`tests/ -q` 全量 **110 passed**（基线 102 + 本 stage 新增 8：tests/integration/test_mcp_server.py 覆盖测试计划 1~8 条，第 9 条由全量回归承担）。测试形态：mcp SDK 客户端 `ClientSession` + `streamablehttp_client(httpx_client_factory=ASGITransport)` 直打真实 app，无需外部进程。

**实测记录**（uvicorn 8000 被占用，起在 8001；真实主库 + 真实 PAT + 真实 LLM 入库/问答）：

- curl JSON-RPC：无 Authorization → 401 + `www-authenticate: Bearer` + `{code,message,requestId}`；initialize → serverInfo `{"name":"kb-saas","version":"0.1.0"}` + 完整 instructions；tools/list 恰好 4 工具（annotations 齐全，描述 37~80 字符）；kb_list_kbs 返回验收库；kb_query 真实问答 7.5s 返回 462 字带引用答案（citations 1 chunk）且 conversation 落库（REST 会话列表可见 msg_count=2）；连续两个无 `Mcp-Session-Id` 头请求均成功（stateless）；只读 PAT 调 kb_upload_document → isError=true content=`{"code":"INSUFFICIENT_SCOPE",...}`；REST 同 PAT 建库/上传与 MCP 工具互通；
- mcp SDK 客户端（ClientSession + streamablehttp_client 打真实进程）：initialize → tools/list → tools/call kb_list_documents（返回 processed 文档）全通；
- 验收用 PAT 测后已吊销，临时明文文件已删除。

**偏差点汇总**：① 见上述 lifespan 两处实现层偏差与 mount 307/DNS rebinding 说明；② kb_list_kbs/kb_list_documents 的 `document_count` 未提供（蓝本标注可选；按 workspace 查引擎状态表需要创建引擎实例，列表工具不应有此开销，后续有需求再加）；③ kb_query 固定开新会话（工具无 session_id 入参，进阶参数第一批不暴露，与蓝本一致）；④ 上传工具 `content_type` 参数保留在 inputSchema 但实现不消费（提取按扩展名，与 REST/引擎一致）；⑤ Claude Desktop 人工挂载实测留 Stage 7 smoke 第 6 步复验（本 stage 以官方 SDK 客户端 + curl 等价验证全链路）。
