# MVP6 最终报告 — Agent Readiness 改造

> **日期**：2026-12-15　**分支**：`feature/mvp6-agent-readiness`　**pytest 全量**：124 passed（约 37s，无回归，主窗口复验）　**smoke**：`scripts/smoke_mvp6.sh` 7/7 PASS（本地 BASE=http://localhost:8001）
>
> MVP6 目标：让 kb-saas 对 AI Agent 可发现、可读懂、可调用，以 Ora 四层评分模型（Discovery 20% / Access 30% / Usability 40% / Payments 10%）为验收标尺。Stage 0~7 全部交付，每 Stage 独立 commit（198ee15 规划 → 78bc3b5 Stage 7 用户决策，共 12 个 commit）。

## 1. 决策对照（D1~D10）

依据《MVP6规划.md》§6 逐条核对，**不得发明新决策**——实现中的偏离均为实现层适配，不构成事实决策；Stage 7 review 后新增的两项用户决策单独注明。

| # | 决策内容 | 落地位置 | 与规划偏差 |
|---|---|---|---|
| D1 | MVP6 全量 Stage 0~7，WebMCP 纳入为独立 Stage 5 | Stage 0~7 全部交付；WebMCP 独立成 stage（`src/web/src/webmcp.ts`，后端零改动） | 按规划 |
| D2 | 用户级 PAT（表结构预留 scope，租户级留待多成员场景） | `migrations/012_api_key.sql`（user_id 粒度 + scope CHECK）、`src/app/auth/deps.py`（`kb_` 前缀分流 + `auth_scope`）、`src/app/services/api_key_service.py` | 按规划（租户级 Key 未实现，即规划本意） |
| D3 | 首批 4 工具（列库/列文档/问答/上传），kb_query 取非流式完整答案 | `src/app/mcp_server.py`：kb_list_kbs / kb_list_documents / kb_query / kb_upload_document，kb_query 服务端聚合不走 SSE | 按规划；注记①蓝本可选字段 `document_count` 未提供（列表工具不承担引擎实例开销，stage-4 偏差②）；②Stage 7 用户决策为 kb_query 增可选 `conversation_id` 续话入参（工具仍 4 个，见 §2 Stage 7） |
| D4 | Payments 层暂缓（采用率 <0.1%） | 未实现任何支付代码；仅 `docs/error-codes.md` 预留条目（见 D10） | 按规划 |
| D5 | 异步 job 纳入 Stage 6，作为 SSE 断连统一解法 | `migrations/013_query_job.sql`、`src/app/routers/query.py`（`POST /kb/{kb_id}/query/job` 202 + `GET /queries/{job_id}` 轮询）、`src/app/services/query_service.py`（run_job 后台管线） | 按规划；注记：Stage 7 用户决策为轮询端点增 30/min 限流（kind=poll，规划外增量已记录）；蓝本 SSE 终止事件名写 "end"，实际契约 `done`，一字未改（文档措辞修正，stage-6 偏差③） |
| D6 | HITL 按"可逆性+成本"分级；双保险：首批 MCP 不暴露删除工具；WebMCP 只读 | `src/app/mcp_server.py`（annotations：kb_query `untrustedContentHint=true`、kb_upload_document `readOnlyHint=false` + 描述含"消耗入库额度"；删除工具零暴露由 `tests/integration/test_mcp_server.py` 回归锁 + smoke 步骤 6 断言）；`src/web/src/webmcp.ts` 三工具 `readOnlyHint=true` | 按规划 |
| D7 | MCP 同进程挂载 FastAPI `/mcp`，Streamable HTTP stateless 模式 | `src/app/main.py`：`app.mount("/mcp", mcp.streamable_http_app())` + lifespan 拉起 session manager；stateless 实测（连续两个无 `Mcp-Session-Id` 请求均成功） | 决策按规划；实现层四处适配（holder task 跨 task cancel scope、`attach_registry` 桥接子 app state、POST /mcp 307 重定向、显式关闭 DNS rebinding protection——传输层安全由 PAT 承担），见 stage-4 偏差点 |
| D8 | MCP 配置自助获取：PAT 创建瞬间自动填入片段，此后占位符不回显 | `docs/prototypes/mvp6-prototype.html`（Stage 0 蓝本）→ `src/web/src/views/Developer.vue`（MCP 接入卡：填入/占位两态、明文关闭即销毁、来源 Key 吊销回占位符） | 按规划 |
| D9 | `/openapi.json` 公开维持；`/docs` Swagger UI 线上恢复保留；补 securitySchemes + 错误 schema | `src/app/main.py`（`docs_url="/docs"` 无条件恢复 + `securitySchemes.patBearer`）、`src/app/errors.py`（`ErrorEnvelope` + `err_responses()`）、smoke 步骤 2 断言 patBearer 存在 | 按规划 |
| D10 | 付费分层不在 MVP6 范围；预留 `plan_limit_reached` 错误码，规则校验收口服务层 | `docs/error-codes.md` 预留小节（403，未实现）；校验收口在 kb_service/doc_service 的原则沿用于 Stage 4/6 配额接线 | 按规划（预留未实现，即规划本意） |

**D1~D10 全覆盖，无决策级偏差。** Stage 7 review 后新增两项用户决策（轮询限流 30/min、MCP kb_query 可选 conversation_id 续话令牌）为规划外增量，已记录于 Stage 7 文档与 §2/§6，不回写规划。

## 2. 各 Stage 实现摘要

### Stage 0 — 原型同步（commit da4b314）

遵守"改动设计方案必须同步 HTML 原型"硬规则，新建 `docs/prototypes/mvp6-prototype.html`（复制 mvp3 基础增量修改，约 3.4k 行），mvp3 原型零改动、不触碰任何 `src/` 代码。新增「开发者」顶级视图：① API Keys 管理（列表/生成弹窗/成功弹窗=明文完整等宽展示+警示条+一键复制/吊销确认）② MCP 接入卡（Server URL + Claude Desktop JSON 配置片段，D8 自动填入/占位符两渲染分支）③ API 文档链接卡（`/docs`、`/openapi.json`）。结构校验 20 项 + 交互流 smoke 45 项断言全过，登录守卫/面包屑/复制反馈均按契约验证。

**关键文件**：`docs/prototypes/mvp6-prototype.html`

### Stage 1 — P0 静态发现层（commit 8c5e9ad）

后端真实服务三个发现文件（绕过 SPA fallback）：`/llms.txt`（产品定位/核心端点/鉴权方式/When to use 四章节）、`/robots.txt`（OAI-SearchBot/Claude-SearchBot/ClaudeBot/PerplexityBot/GPTBot 五段显式放行 + `User-agent: *` 兜底 + 私有路径 Disallow）、`/sitemap.xml`（`settings.site_public_url` 拼绝对 URL）。前端 index.html 从空 SPA 壳补齐为可读入口页：meta description / og 组 / canonical（`__SITE_URL__` 构建注入单源）/ JSON-LD(SoftwareApplication) / noscript 保底。修复 SPA 假 200：vite 侧 `spa-fallback-guard` 插件 404 白名单 + prod 侧 catch-all 仅服务前端路由前缀，未知路径统一 404 JSON；`/docs` 无条件恢复（D9）。pytest 全量 88 passed（新增 test_discovery 6 条），curl 清单三形态实测全过。

**关键文件**：`src/app/routers/discovery.py`、`src/app/main.py`、`src/app/config.py`、`src/web/vite.config.ts`、`src/web/index.html`、`tests/integration/test_discovery.py`

### Stage 2 — 错误码规范化（commit 2fc0f33）

`RateLimitError` 增 `retry_after/limit/remaining` 窗口信息，分钟窗口经 `RETURNING count, window_start` 精确计算 Retry-After，日配额取距次日 0 点秒数；全局异常处理器仅对 RateLimitError 分支挂 `Retry-After` + RFC RateLimit 头族，body 结构不变。OpenAPI 错误响应统一挂 `ErrorEnvelope` typed schema（`err_responses()` helper 供各 router 复用）。`docs/error-codes.md` 首版固化 10 个 code（grep 交叉核对无漏网）+ `plan_limit_reached` 预留小节（D10）。curl 实测自愈闭环：打爆限流后 `sleep $(Retry-After)` 重试 200；401/404 实测无任何限流头。pytest 全量 93 passed（新增 test_rate_limit_headers 5 条）。

**关键文件**：`src/app/errors.py`、`src/app/ratelimit.py`、`src/app/services/quota_service.py`、`docs/error-codes.md`、`tests/integration/test_rate_limit_headers.py`

### Stage 3 — PAT 鉴权（commit 90b91d4）

migration 012 建 `api_key` 表（SHA-256 哈希 + prefix + scope CHECK，DDL 与契约逐字段一致）；`/auth/api-keys` 三端点（生成明文仅返回一次、活跃上限 20 把 409、吊销 204）；`auth/deps.py` 按 `kb_` 前缀分流第三类凭证（PAT 与 JWT 并存、实时回库语义一致），`CurrentUser.auth_scope` + `require_scope_write` 贯通全部写端点（只读 PAT 写操作 → 403 INSUFFICIENT_SCOPE，查询类不挂）。前端「开发者」控制台页按 Stage 0 原型逐屏实现（含 D8 自动填入），走查中修复 `/developer` 路由白名单可达性缺陷。Agent 实用验收 15 步全 PASS（读写/只读/吊销/越权矩阵）；明文 key 零落日志（只出 prefix）。pytest 全量 101 passed + 1 条既有 flaky（PG 时钟容差，与本 stage 无关，随本 commit 修复）。

**关键文件**：`migrations/012_api_key.sql`、`src/app/repos/api_key_repo.py`、`src/app/services/api_key_service.py`、`src/app/auth/deps.py`、`src/app/routers/auth.py`、`src/web/src/views/Developer.vue`、`tests/integration/test_api_keys.py`

### Stage 4 — MCP Server（commit df52477）

官方 SDK `mcp==1.30.0`，FastMCP `stateless_http=True` 同进程挂载 `/mcp`（D7，不新建端口/进程）；PAT 鉴权中间件 + contextvar 传递身份，未授权 401 + `WWW-Authenticate: Bearer`；4 工具 annotations 齐备（描述 37~80 字符、inputSchema 全类型化），kb_query 非流式聚合带引用且与 REST 会话互通，配额限流与 REST 同账本；删除工具零暴露（测试锁 + instructions 明示）。lifespan 用 holder task 拉起 session manager（anyio 跨 task cancel scope 踩坑，与 conftest 夹具共用且幂等）。实测：curl JSON-RPC 全链路 + mcp SDK 客户端打真实进程全通，kb_query 真实问答 7.5s 返回 462 字带引用答案，只读 PAT 调上传工具 `isError=true` INSUFFICIENT_SCOPE。pytest 全量 110 passed（新增 test_mcp_server 8 条）。

**关键文件**：`src/app/mcp_server.py`、`src/app/main.py`、`requirements.txt`（+lock）、`tests/integration/test_mcp_server.py`

### Stage 5 — WebMCP（commit d55ff29）

新建 `src/web/src/webmcp.ts` 唯一收口：feature detection（`'modelContext' in document`）不支持时一条 debug 日志后静默跳过（无请求、无 UI 变化、无报错——D1 无风险降级）；注册 3 个只读工具 `list_knowledge_bases` / `search_kb` / `query_kb`（`readOnlyHint: true`、schema 全类型化、description ≥20 字符）；handler 复用 `chat.ts` SSE 流聚合全文（行缓冲防事件截断），错误转 Agent 可读文本（401 引导登录、429 转述 RATE_LIMITED），模块级 flag 幂等注册。后端零改动，不注册任何写/删除工具（D6）。54 项静态契约断言全过（rolldown 打包真实文件）；模拟宿主走查已执行（CORS 预检、未登录 401 分支、转换产物符号核验）。

**上线后审计复测（2026-12-15）**：`npx ax@0.20 webmcp-audit`（前端 SPA 审计）首测 94/A——唯一 warning 为 Trust 层 `injection-surface`（工具 description 内"请先调用 X"类命令式引导被判定为元数据注入面）。整改：3 个工具 description 与 kb_id 参数描述改纯事实陈述句（kb_id 缺省行为如实描述，工具间引导语义移至 handler 运行结果文本——该处不是元数据注入面）；同批修复 vite dev 下 `/openapi.json` 被 `isViteInternal` 扩展名正则放行后落 spa fallback 回 HTML 假 200（加入代理白名单，dev 所见即 prod 真实产物）。复测 **100/A+，四层全满分、零 warning**（`npm run build` 终验通过）。

**关键文件**：`src/web/src/webmcp.ts`、`src/web/src/main.ts`

### Stage 6 — 查询异步 job（commit 190b8ec）

migration 013 建 `query_job` 表（故意不加外键，会话中途删除仍能走到 failed 终态）；`POST /kb/{kb_id}/query/job` 提交 202 + job_id（提交即计配额，参数级 404 不烧窗口）、`GET /queries/{job_id}` 轮询（LEFT JOIN conversation_message 单一事实来源）；后台任务模块级持有引用 + 无界队列订阅表，assistant 落库与 mark_completed 同事务，异常分支独立于转发层，lifespan 启动 `fail_stale` 扫尾。SSE 重构为订阅转发：客户端断开仅退出转发、生成完整落库（待解决问题 §2.1 期望达成），事件契约 `meta → citations → token → done` 一字未改（Web 前端零改动）。实测：202 → 429 头族 → 约 12s completed 全链路零 SSE 客户端；断连回归锁（真实 uvicorn 真 TCP FIN）锁住"转发取消、后台存活"。pytest 全量 121 passed（test_query_job 10 条 + test_query_contract 契约锁 1 条）。

**关键文件**：`migrations/013_query_job.sql`、`src/app/repos/query_job_repo.py`、`src/app/services/query_service.py`、`src/app/routers/query.py`、`docs/待解决问题.md`（§2.1/§3.4 关闭）、`tests/integration/test_query_job.py`

### Stage 7 — 回归与验收 + review 修复 + 用户决策（commit 3880bfc / 33736f9 / 78bc3b5）

pytest 全量 124 passed（2026-12-15 复验，约 37s，无回归）；`scripts/smoke_mvp6.sh` 新建并本地跑通 7/7 PASS（纯 curl+python3、不依赖 pytest 夹具、临时资源自清理）；CI 门禁样例 `.github/workflows/agent-readiness.yml` 落盘（仓库未启用 CI，样例随报告交付，AUDIT_URL 待公网配置）。整体 code review 修复：只读 PAT 生成/吊销 Key 提权链 403（安全）、非法 UUID 吊销 404、error-codes.md 补 INSUFFICIENT_SCOPE、llms.txt 与开发者页 MCP 状态更新。**用户决策两项落地**：① 轮询限流 30/min——`GET /queries/{job_id}` 挂 `enforce_rate_limit(kind="poll", per_minute=30)`（poll 独立窗口同账本、非法 UUID/非本人 404 先行不烧窗口、429 带完整头族）；② MCP kb_query 可选 `conversation_id` 续话令牌（用户"方案 1"命名：入参/出参同名，工具层映射到服务层 session_id；不传=新建会话行为零变化，传不存在/越权值 → isError NOT_FOUND 与 REST 404 一致）。公网 ax audit 经用户决策暂不部署（标记遗留，见 §4/§6）。

**关键文件**：`scripts/smoke_mvp6.sh`、`.github/workflows/agent-readiness.yml`、`src/app/routers/query.py`、`src/app/mcp_server.py`、`src/app/config.py`、`tests/integration/test_query_job.py`、`tests/integration/test_mcp_server.py`、`docs/mvp6-stages/MVP6最终报告.md`

## 3. 测试清单

### pytest 全量：MVP5 收官基线 82 → MVP6 全量 124 passed

`pytest --collect-only` 实测 124 collected；`git diff main...HEAD --stat -- tests/` 共 8 个文件、+1882 行。明细（数量为 `--collect-only` 逐文件统计）：

**既有（MVP5 收官，12 个文件 82 条）**：

| 文件 | 条数 |
|---|---|
| tests/unit/test_services.py | 9 |
| tests/unit/test_query_config.py | 8 |
| tests/unit/test_email_verification_repo.py | 9 |
| tests/integration/test_flow.py | 5 |
| tests/integration/test_sessions.py | 5 |
| tests/integration/test_excerpts.py | 3 |
| tests/integration/test_doc_meta.py | 5 |
| tests/integration/test_email_register.py | 12 |
| tests/integration/test_password_reset.py | 13 |
| tests/integration/test_query_contract.py | 2（既有） |
| tests/integration/test_citations.py | 4 |
| tests/integration/test_graph.py | 7 |

**MVP6 新增（新文件 41 条 + 既有文件增补 1 条 = 42 条，82 + 42 = 124）**：

| 文件 | 条数 | Stage | 覆盖 |
|---|---|---|---|
| tests/integration/test_discovery.py | 6 | Stage 1 | 三发现文件 Content-Type/章节、未知路径 404、prod 形态、/docs 存在性 |
| tests/integration/test_rate_limit_headers.py | 5 | Stage 2 | 分钟窗口四头、日配额 Retry-After、body 结构、非 429 无限流头、回滚语义、openapi $ref、ErrorEnvelope 对照 |
| tests/integration/test_api_keys.py | 9 | Stage 3 | 生成/明文唯一性/scope 贯通矩阵/吊销/隔离/上限/securitySchemes |
| tests/integration/test_mcp_server.py | 10 | Stage 4（8）+ Stage 7（+2） | 握手/工具矩阵/401 challenge/INSUFFICIENT_SCOPE/kb_query 互通/限流贯通/越权/删除工具零暴露；Stage 7 增 conversation_id 续话与非法 id 两用例 |
| tests/integration/test_query_job.py | 11 | Stage 6（10）+ Stage 7（+1） | 提交/轮询/落库完整/failed/SSE 断连/契约回归/归属/重启扫尾/提交即计；Stage 7 增 test_poll_rate_limit_429_headers |
| tests/integration/test_query_contract.py | +1 | Stage 6 | SSE 事件序列契约锁（meta→citations→token×N→done） |

另有非测试文件修订：`tests/conftest.py`（共享夹具扩展，支撑 MCP/job 测试）、`tests/unit/test_email_verification_repo.py`（时钟容差修复，非新增用例）。

### smoke 7 步（`scripts/smoke_mvp6.sh`，本地 2026-12-15，BASE=http://localhost:8001，7/7 PASS）

| 步骤 | 内容 | 结果 |
|---|---|---|
| 1 | `GET /health` → 200 | PASS |
| 2 | 静态发现层：/llms.txt、/robots.txt（text/plain）、/sitemap.xml（application/xml）、/docs、/openapi.json（含 patBearer）全 200；未知路径 → 404 统一 JSON（假 200 复查） | PASS |
| 3 | REST 闭环：注册（@test-smoke.example.org 独立后缀）→ 登录 → 建库 → 上传 txt → 轮询 processed | PASS |
| 4 | SSE 问答：meta/citations/token/done 事件齐全，回答含引用，会话历史 user/assistant 完整带 citations 快照 | PASS |
| 5 | PAT 链路：API 创建只读 Key → curl Bearer 列库 200 → 写端点 403 INSUFFICIENT_SCOPE → 吊销后 401 UNAUTHORIZED | PASS |
| 6 | MCP 链路：initialize（serverInfo.name=kb-saas）→ tools/list 恰好 4 工具无删除类 → 读写 PAT kb_query 返回带引用答案 | PASS |
| 7 | 异步 job：202 → 轮询 completed（answer 非空 + citations）→ 清理（删库/吊销读写 PAT 均 204） | PASS |

任一步失败即退出非零（`set -euo pipefail`）；步骤 4/6/7 真实生成各限 60s；已知 papercut：POST `/mcp`（无斜杠）307 → `/mcp/`，脚本以 `curl -L` 等价模拟（见 §6）。

### 浏览器走查（回归确认）

走查清单按 stage-7 测试计划第 4 项：登录 → 开发者页（Key 生成/吊销/MCP 片段）→ 问答 → 图谱 → 摘录收藏。已有留痕：

- **Stage 3 开发者页三层验证**：`npm run build` 无 TS 错误 + dev 路由 200 + 模块编译加载 + UI 对照原型逐屏；
- **Stage 5 模拟宿主走查**：CORS 预检 200、未登录 401 分支吻合、转换产物符号核验；
- **2026-12-15 真实浏览器实操（8001 access log 留痕）**：登录令牌刷新（HttpOnly Cookie 路径 `/auth/refresh`→200）→ 知识库列表 → 建库 201 → 文档列表 → 图谱 overview → 开发者页 `/auth/api-keys`，全部 200、无错误请求——覆盖五页清单中的知识库 / 图谱 / 开发者三页；
- smoke 步骤 4：SSE 事件序列与 Web 前端契约一致（问答页后端契约层验证）。

问答 / 摘录两页的前端代码 MVP6 零改动（Stage 1 仅 index.html、Stage 3/7 仅 Developer.vue），回归风险集中在构建产物与 API 兼容层，已被上述证据覆盖；逐页 UI 截图级复验建议随公网部署批次执行。

## 4. Ora ax audit 前后对比

**用户决策（2026-12-15）：暂不部署公网，audit 标记为遗留。** 规划基线预估 <40（§2 自测：Discovery/Access 层全缺或基本全缺）；基线确立方式 = 公网部署后 `npx ax@0.20 audit <公网URL>` 首扫，对比表待首扫后回填：

| 层（权重） | 基线首扫（待公网部署后） | 复扫终值（待修复回补后） |
|---|---|---|
| Discovery (20%) | — | — |
| Access (30%) | — | — |
| Usability (40%) | — | — |
| Payments (10%) | — | — |
| **总分** | — | — |

> 基线预估 <40，待公网部署后首扫确立。CI 门禁样例已交付：`.github/workflows/agent-readiness.yml`（workflow_dispatch + 每周一 03:00 UTC 定时；`AUDIT_URL` 走 repo secret、`--min-score` 走 repo variable `AX_MIN_SCORE`，均待公网部署后配置；exit code 非零即门禁失败）。audit 扫描前提：prod 形态（静态托管 + catch-all 白名单 + `/docs` 保留 + JSON-LD 已注入），扫 dev/localhost 形态无意义。

## 5. Agent 实用走查记录

### PAT + curl 全链路（Stage 3 实测，8001，15 步全 PASS；smoke 步骤 5 每轮复验）

注册拿 JWT → 创建读写/只读 PAT → **读写 PAT**：列库 200 / 建库 201 / 上传 200 / 列文档 200 → **只读 PAT**：列库/列文档 200，建库/上传/删库 403 `INSUFFICIENT_SCOPE`（details={scope:"read_only", required:"read_write"}）→ 吊销 204 → 吊销后调用 401 `UNAUTHORIZED` → 重复吊销 409 → `/openapi.json` securitySchemes 含 patBearer。明文 key 后端日志出现 0 次（只出 prefix）。

### MCP 实测（Stage 4 实测，8001，真实 PAT + 真实 LLM；smoke 步骤 6 每轮复验）

curl JSON-RPC：无 Authorization → 401 + `www-authenticate: Bearer`；initialize → serverInfo `{"name":"kb-saas","version":"0.1.0"}` + instructions；tools/list 恰好 4 工具（annotations 齐全）；kb_query 真实问答 7.5s 返回 462 字带引用答案（citations 1 chunk）且会话落库（REST 会话列表可见 msg_count=2）；连续两个无 `Mcp-Session-Id` 头请求均成功（stateless）；只读 PAT 调 kb_upload_document → isError=true `INSUFFICIENT_SCOPE`；mcp SDK 客户端（ClientSession + streamablehttp_client）initialize → tools/list → tools/call 全通。Stage 7 增补实测：kb_query 带 `conversation_id` 两轮续话（第二轮注入第一轮历史，REST 可见完整两轮；不存在/越权/非法格式 → NOT_FOUND）。

### Claude Desktop 真机挂载

**遗留**（用户决策）：桌面端需真实公网 https（不连 localhost 的 server URL），与公网部署同批执行；开发者页配置片段（Claude Desktop JSON，一键复制）已就绪。本里程碑以官方 SDK 客户端 + curl JSON-RPC 等价验证全链路。

## 6. 遗留与 Backlog

| # | 项 | 说明 |
|---|---|---|
| 1 | 公网部署 + ax audit 首扫/复扫 | 用户决策（2026-12-15）暂不部署。部署前置：`SITE_PUBLIC_URL` 真实域名、`CORS_ORIGINS` 列真实前端域名、`APP_ENV=prod`（静态托管 + catch-all 白名单 + `/docs` 保留生效）。部署后首扫立基线（预估 <40）→ 修复回补 → 复扫取终值 → 配置 `AUDIT_URL`/`AX_MIN_SCORE` 触发 `.github/workflows/agent-readiness.yml` |
| 2 | Claude Desktop 真机挂载实测 | 依赖公网 https；配置片段已在开发者页就绪（见 §5） |
| 3 | `/mcp` 307 redirect papercut | POST `/mcp`（无斜杠）被 mount 子 app redirect_slashes 回 307 → `/mcp/`；官方 SDK 客户端按规范自动跟随同源 307（保留方法+请求体），curl 以 `-L` 等价；MCP 1.30.0 已知行为，记录不改 |
| 4 | create_session 显式 MCP 工具 | Backlog 不实现（Stage 7 用户决策：conversation_id 续话令牌已覆盖 Agent 多轮诉求）。若未来需区分 web/agent 来源会话，需 migration 014 给 `conversation_session` 加 origin 列 |
| 5 | 会话清理策略 | Agent 隐式新建会话（kb_query 不传 conversation_id 即新建）随调用量累积，需清理/复用策略（与 #4 的 origin 区分相关联） |
| 6 | D10 付费分层 | `plan_limit_reached` 错误码已预留（error-codes.md）；实现时校验收口 kb_service/doc_service，等级与上限挂租户侧结构化存储（与 Credit 配额体系对齐）；存量和窗口两类配额均在服务层 |
| 7 | MCP registry 注册评估 | 规划 §5 预留：MVP6 作为 Agent Experience 首个里程碑，完成后评估注册 MCP registry（研究文档 P2，本次 Backlog） |

**《docs/待解决问题.md》同步记录**：§2.1（SSE 断开回答不完整）已随 Stage 6 关闭 ✅（方案 = 查询异步 job + SSE 订阅转发，2026-12-15）；§3.4 Backlog 总表"SSE 生成与推送解耦"行同步标记。
