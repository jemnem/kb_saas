# MVP6 规划 — Agent Readiness 改造

> 2026-12-15 初稿。目标：让 kb-saas 对 AI Agent 可发现、可读懂、可调用，以 Ora 四层评分模型（ora.ai）为验收标尺。基线自测与阶段方案已定，决策点 D1~D5 见 §6。审核通过后再拆分为 stage 文档。

## 1. MVP6 做什么

以《[agent-readiness-guide](../../../opencode/agent-readiness-guide.md)》与《[AI-Agent-Friendly改造研究.md](../AI-Agent-Friendly改造研究.md)》为输入，把研究文档的 P0/P1/P2 结论落成代码，共 5 件事：

| # | 功能 | 一句话定义 | 现有基础 |
|---|---|---|---|
| 1 | **P0 静态发现层** | llms.txt、robots.txt、sitemap、前端 meta/noscript/JSON-LD，让 Agent 抓得到、读得懂 | 全部缺失，且 SPA fallback 存在假 200 陷阱 |
| 2 | **错误码规范化** | 429 + Retry-After/RateLimit 头，错误模型写入 OpenAPI schema，让 Agent 能凭错误自愈 | JSON 错误结构 `{code, message, requestId}` 已统一，缺限流头与 schema 化 |
| 3 | **PAT 鉴权** | 用户级个人访问令牌，Agent 可凭令牌直接调 API（读/写两种作用域） | deps.py 依赖注入结构支持扩展第三类凭证 |
| 4 | **MCP Server** | Streamable HTTP 传输，首批 4 工具，让 Claude/Cursor 等桌面 Agent 原生挂载 kb-saas | 无任何 MCP 代码 |
| 5 | **WebMCP** | 前端 `document.modelContext` 注册只读工具，让浏览器内 Agent（ChatGPT 桌面端等）发现并调用页面能力 | 无任何 WebMCP 代码 |

**明确不做（本次）**：Payments 层（x402/MPP/UCP，全网采用率 <0.1%，维持研究文档 P3 观望结论）、OAuth 2.0 完整授权服务器、句级溯源、定价页（无商业化定价）。

## 2. 基线自测（2026-12-15 实测）

| 层（权重） | 实测结论 | 具体证据 |
|---|---|---|
| Discovery (20%) | 🔴 全缺 | `/llms.txt` `/robots.txt` `/sitemap.xml` 均不存在；**SPA fallback 将未知路径全部返回 HTML 200**（假阳性，比 404 更糟） |
| Access (30%) | 🔴 基本全缺 | index.html 空 SPA 壳；无 meta description / JSON-LD / og / canonical / noscript；无定价信息。已有项：`/openapi.json` 200（25 端点）、`/docs` 200（非 prod） |
| Usability (40%) | 🟡 有地基无入口 | REST API 全量 + JSON 错误结构达标；但无 API Key/PAT（Agent 无法鉴权）、无 MCP、限流无 Retry-After/RateLimit 头（代码 grep 确认）、查询仅 SSE 出口 |
| Payments (10%) | ⬜ 暂缓 | 无支付，维持观望 |

**自测方法**：curl 清单级逐项检查（本地服务 8000/5173）+ 代码 grep 验证。Ora 云端评分（`npx ax@0.20 audit`）需公网 URL，本地无隧道工具（ngrok/cloudflared 未安装），留待 Stage 7 部署后执行，并作为最终验收。

## 3. 阶段路线

```mermaid
graph TD
    S0["Stage 0 原型同步<br/>mvp6-prototype.html"] --> S1["Stage 1 P0 静态层<br/>llms.txt / robots / sitemap / meta"]
    S1 --> S2["Stage 2 错误码规范化<br/>429 头 + OpenAPI 错误 schema"]
    S2 --> S3["Stage 3 PAT 鉴权<br/>api_key 表 + 接口 + 控制台页"]
    S3 --> S4["Stage 4 MCP Server<br/>Streamable HTTP + 4 工具"]
    S4 --> S5["Stage 5 WebMCP<br/>前端只读工具注册"]
    S5 --> S6["Stage 6 异步 job 模型<br/>202 + 轮询"]
    S1 --> S6
    S6 --> S7["Stage 7 回归与验收<br/>公网 ax audit + CI 门禁"]
    S5 --> S7
```

| 阶段 | 产出 | 要点 |
|---|---|---|
| Stage 0 | 新建 `docs/prototypes/mvp6-prototype.html`：开发者控制台页（PAT 生成/吊销 + API 速查 + llms.txt 草案预览），基础沿用 mvp3-prototype | 遵守"方案与原型不同步"硬规则 |
| Stage 1 | 后端静态路由：`/llms.txt`（真实 text/plain，含 when-to-use 章节）、`/robots.txt`（放行 AI 搜索爬虫、屏蔽私有路径）、`/sitemap.xml`；前端 index.html 补 meta description / og / canonical / JSON-LD(SoftwareApplication) / noscript 保底内容；**修复 SPA 假 200**（未知路径不再回 HTML 壳）；prod 公开 `/openapi.json` + **`/docs` 恢复保留**（D9） | 关键陷阱：静态文件必须由后端真实服务，绕过 SPA fallback |
| Stage 2 | RateLimitError 全链路补 `Retry-After` + RFC RateLimit 头（复用 PG 窗口限流的窗口信息）；OpenAPI 中错误响应统一挂 typed schema（参考 RFC 9457 精神，沿用现有 `{code, message, requestId}` 结构）；错误码表固化到文档 | 改动集中在 errors.py / ratelimit.py / 各 router 声明 |
| Stage 3 | migration `0xx_api_key`（user_id + key_hash + scope 只读/读写 + name + last_used_at + revoked_at）；生成/列表/吊销接口（明文仅返回一次）；`auth/deps.py` 扩展第三类凭证（Bearer PAT 与 JWT 并存识别）；前端「开发者」控制台页：① API Keys 管理 ② MCP 接入卡片（server URL + 一键复制配置片段，PAT 创建时自动填入，D8；片段在 Stage 4 上线后激活）③ API 文档链接（`/docs`、`/openapi.json`） | PAT 沿用用户身份，落在其隐式租户内；表结构预留 scope 平滑升级租户级 Key |
| Stage 4 | MCP Server（官方 Python SDK，Streamable HTTP，**同进程挂载 FastAPI `/mcp` 路径，stateless 模式**，D7），工具：`kb_list_kbs` / `kb_list_documents` / `kb_query`（非流式完整答案+引用）/ `kb_upload_document`（描述标注"消耗入库额度"）；带 server identity + instructions + 工具 annotations（readOnlyHint/destructiveHint/untrustedContentHint）；**首批不含任何删除工具**（D6 双保险）；PAT 鉴权（scope 贯通工具层，只读 PAT 调写工具 403），未授权 401 + challenge；MCP 流量走同一配额+限流 | 工具描述 ≥20 字符、inputSchema 全类型化；复用现有服务层，不走 SSE |
| Stage 5 | 前端入口注册只读工具（`search_kb` / `list_knowledge_bases` / `query_kb`）到 `document.modelContext`，带 `readOnlyHint: true` 注解与合法 JSON Schema；**只读，不注册写/删除工具**（D6） | 纯前端增量，不支持的浏览器零影响 |
| Stage 6 | 查询异步化：提交返回 202 + job_id，后台生成完整回复落库，`GET /queries/{id}` 轮询取结果 | 一鱼两吃：Agent 轮询 + 解决《待解决问题》#1 SSE 断连；Web 前端继续走 SSE 不变 |
| Stage 7 | pytest/pytest 全量回归 + smoke；部署公网后 `npx ax@0.20 audit <url>` 复测并输出前后对比；CI 加 `--min-score` 门禁 | 验收标尺 = Ora 评分提升幅度 |

## 4. 验收标准

| 项 | 标准 |
|---|---|
| 清单自检 | 《agent-readiness-guide》§三 自检清单全过（llms.txt 可达、noscript 有内容、robots 放行公共页等） |
| Agent 实用 | 用 PAT + curl 完成"建库→传文档→查询"全链路；Claude Desktop 挂载 MCP 成功调用 kb_query |
| 评分 | 公网 `ax audit` 评分较基线有量化提升（基线待 Stage 7 首次云端扫描确立，预估基线 <40） |
| 回归 | pytest 全量绿、smoke 7 步 PASS、既有前端功能走查不受影响 |

## 5. 与现有规划的衔接

| 关联点 | 说明 |
|---|---|
| 《待解决问题》#1 SSE 断开回答不完整 | Stage 6 异步 job 即其解法，完成后可关闭该条 |
| MVP4/5 邮箱注册与重置密码 | PAT 生成入口挂在开发者控制台，复用现有登录态；不触碰验证码体系 |
| 产品战略栈 Agent Experience 层 | MVP6 即 Agent Experience 的第一个落地里程碑（API/MCP-first 路线），完成后可评估注册 MCP registry（研究文档 P2，本次 Backlog） |
| 前端约定 | 「开发者」页为手写 CSS 风格新页面，走原型先行流程 |

## 6. 决策记录

| # | 决策 | 结论 | 依据 |
|---|---|---|---|
| D1 | MVP6 范围 | **全量 Stage 0~7，WebMCP 纳入为独立 Stage 5**（用户提出，AI 评估采纳：Ora Usability 必查项 + 纯前端低成本 + 无风险降级） | 2026-12-15 用户确认 |
| D2 | 鉴权形态 | **用户级 PAT**（当前一人一租户，PAT 契合；表结构预留 scope，租户级 Key 留待多成员场景） | 2026-12-15，用户确认用户/租户模型后采纳推荐 |
| D3 | MCP 工具集 | 首批 4 工具：列库 / 列文档 / 问答 / 上传；kb_query 取非流式完整答案 | 研究文档 §3.3，问答工具服务端聚合不走 SSE |
| D4 | Payments 层 | 暂缓，维持研究文档 P3 观望 | 全网采用率 <0.1% |
| D5 | 异步 job 纳入 | 纳入 Stage 6，作为 SSE 断连问题的统一解法 | 研究文档 §3.3④"一鱼两吃" |
| D6 | HITL 分级 | 按"可逆性 + 成本"分级：只读免确认；新建/上传不强制（可逆+配额兜底，工具描述标注"消耗入库额度"）；删除文档/知识库 `destructiveHint: true` 需人工确认。**双保险：首批 MCP 不暴露任何删除工具**（最强 HITL 是不暴露）；WebMCP 只注册只读工具，写操作不进浏览器内 Agent | 2026-12-15 用户提出删除类高危操作需人工介入，AI 按 MCP 注解规范给出分级 |
| D7 | MCP 架构 | **同进程挂载现有 FastAPI（`/mcp` 路径），不独立建服务**：单节点部署，直接复用 PAT 鉴权链路/repos/services/配额/限流/requestId 日志；Streamable HTTP 用 stateless 模式（无会话亲和，为未来多节点扩容留路）；未来流量长大再拆节点（服务层已模块化，搬代码即可） | 2026-12-15 用户提出部署节点数与安全性问题 |
| D8 | MCP 配置自助获取 | 登录用户在「开发者」控制台直接获取 MCP 接入配置：server URL + 一键复制配置片段（Claude Desktop/Cursor 格式），PAT 在创建成功那一刻自动填入片段（明文唯一出现机会），之后卡片留占位符不回显旧令牌 | 2026-12-15 用户提出 |
| D9 | OpenAPI 公开策略 | **`/openapi.json` 公开（现状 prod 已公开，维持），安全边界在鉴权/限流/配额而非文档保密**；补 securitySchemes（PAT Bearer）+ 错误 schema（Stage 2）+ 未来内部端点生成 spec 时过滤；**`/docs` Swagger UI 线上从关闭改为保留**（与现状相反，待用户最终确认） | 2026-12-15 用户提出权衡安全性 |
| D10 | 付费分层与 MCP 的关系 | 未来"免费 1 库 1 文档、付费按等级多库多文档"的准入规则**天然被 MCP 继承，无需 MCP 层预留逻辑**；硬性原则：规则校验收口在服务层（kb_service/doc_service），路由层与前端只做提示不承担校验；预留两点：①语义化错误码 `plan_limit_reached`（带等级/上限/升级提示，Agent 凭此向用户解释，与 quota_exceeded 同族）②等级与上限挂在租户侧结构化存储（与产品战略栈 Credit 配额体系对齐）。注意存量配额（count 校验）与现有窗口配额（PG 窗口表）是两类校验，均在服务层实现。付费分层本身不在 MVP6 范围 | 2026-12-15 用户提出长远付费分层规划 |

## 7. 执行规则（沿用既有约定）

- 每个 Stage 完成单独 commit；整体完成后统一 code review + 最终报告，不分阶段审核。
- 改动设计方案必须同步 HTML 原型。
- 服务验证在 agent 会话内用后台进程（run_in_background），长驻服务留给用户跑 `./scripts/dev.sh`。
