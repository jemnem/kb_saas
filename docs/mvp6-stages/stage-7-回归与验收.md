# Stage 7 — 回归与验收：pytest 全量 + smoke + 公网 ax audit + CI 门禁 + 最终报告

> 拆自《MVP6规划.md》§3 Stage 7 行。决策依据：§2（Ora 云端评分 `npx ax@0.20 audit` 需公网 URL，作为最终验收；基线预估 <40，以 Stage 7 首次云端扫描为准）、§4（验收四条标准：清单自检 / Agent 实用 / 评分 / 回归）。**验收标尺 = Ora 评分提升幅度**。

## 目标

1. pytest 全量回归（既有 + MVP6 新增）全绿；
2. smoke 步骤（含 MVP6 新链路）全 PASS；
3. 部署公网后 `npx ax@0.20 audit <url>` 复测，输出与基线的前后对比；
4. CI 加 `--min-score` 门禁样例；
5. 输出《MVP6最终报告.md》。

## 前置知识

- **现有测试矩阵**：`tests/unit/`（test_services、test_query_config、test_email_verification_repo）+ `tests/integration/`（test_flow、test_sessions、test_excerpts、test_doc_meta、test_email_register、test_password_reset、test_query_contract、test_citations、test_graph）+ 顶层 `check_*.py` 冒烟脚本；MVP5 收官基线 82 绿（MVP4 69 + 新增 13）；
- **smoke 现状**：`scripts/smoke.sh` = 健康检查 + `tests/check_stage5_e2e.py` 端到端闭环（注册→建库→上传→轮询→SSE 提问→删文档→再问→删库）；MVP6 规划 §4 验收表要求"smoke 7 步 PASS"——本 stage 把 7 步定义固化（见下）；
- **audit 工具**：`npx ax@0.20 audit <url>`（ora.ai 的 Agent Readiness 评分 CLI，四层模型 Discovery 20% / Access 30% / Usability 40% / Payments 10%）；本地无隧道工具，必须公网部署后执行；
- **部署前置**：`SITE_PUBLIC_URL` 配真实域名（Stage 1）、CORS_ORIGINS 列真实前端域名（config 既有约束）、`APP_ENV=prod` 下 `/docs` 保留（D9）、prod 静态托管 + catch-all 白名单生效（Stage 1）。

## 任务清单（checkbox）

### pytest 全量回归
- [x] 全量跑测并记录数量（既有 unit + integration 全绿；预期含 MVP6 新增：test_discovery、test_rate_limit_headers、test_api_keys、test_mcp_server、test_query_job）；
- [x] 专项回归核对清单：429 头族不破限流语义（回滚计数）；JWT 与 PAT 并存不互扰；SSE 契约（事件序列）与 Web 前端走查一致；MCP tools/list 恰好 4 工具、无删除工具；静态发现层三文件 Content-Type 正确。

### smoke 7 步（固化进 `scripts/smoke_mvp6.sh`，保留既有 smoke.sh 不回归）
- [x] **步骤 1** `GET /health` → 200；
- [x] **步骤 2** 静态发现层：`/llms.txt`、`/robots.txt`、`/sitemap.xml`、`/docs`、`/openapi.json` 全 200 且 Content-Type 正确；未知路径 404（假 200 复查）；
- [x] **步骤 3** REST 闭环（复用 check_stage5_e2e.py）：注册/登录 → 建库 → 上传 → 轮询就绪；
- [x] **步骤 4** SSE 问答：提问 → 回答含引用 → 会话历史完整；
- [x] **步骤 5** PAT 链路：创建只读 Key → `curl -H "Authorization: Bearer kb_..."` 列库/查询 200 → 只读调写端点 403 INSUFFICIENT_SCOPE → 吊销后 401；
- [x] **步骤 6** MCP 链路：`POST /mcp` 握手 initialize → tools/list = 4 工具 → 读写 PAT 调 kb_query 成功返回带引用答案；
- [x] **步骤 7** 异步 job：`POST /kb/{id}/query/job` → 202 → 轮询至 completed → answer 完整 → 清理资源（删文档/删库）；
- [x] 每步失败即退出非零（沿用 smoke.sh 的 `set -euo pipefail` 惯例）。

### 公网 ax audit

> 用户决策（2026-12-15）：暂不部署公网，本节四项全部标记遗留（对比表与部署前置详见《MVP6最终报告.md》§4/§6）。

- [ ] 部署公网（域名 + HTTPS），确认 `SITE_PUBLIC_URL`、CORS、`APP_ENV=prod` 就绪；
- [ ] `npx ax@0.20 audit <公网URL>` 首扫记录为**基线**（预估 <40——若历史上有公网部署记录可用其历史扫描为对比基线，否则以首扫为准）；
- [ ] 输出前后对比表：四层逐项分数 + 总分（模板见最终报告）；
- [ ] 对未达标项（尤其 Usability 层 Agent 实用项）逐条回溯到 stage 文档的验收标准，能修即修、修不了的进 Backlog。

### CI 门禁样例
- [x] 提供 GitHub Actions 门禁样例（写入最终报告 + `.github/workflows/agent-readiness.yml`，若仓库未启用 CI 则仅落样例文件并注明）：
```yaml
name: agent-readiness
on:
  workflow_dispatch:
  schedule:
    - cron: "0 3 * * 1"   # 每周一 03:00 UTC
jobs:
  ax-audit:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - name: Ora agent-readiness audit
        env:
          AUDIT_URL: ${{ secrets.AUDIT_URL }}
        run: npx ax@0.20 audit "$AUDIT_URL" --min-score "${{ vars.AX_MIN_SCORE || 40 }}"
```
（`--min-score` 值进 repo variable `AX_MIN_SCORE`，随评分提升调高；exit code 非零即门禁失败。）

### 最终报告
- [x] 按《MVP6最终报告.md》模板成稿（模板见下）——2026-12-15 成稿：`docs/mvp6-stages/MVP6最终报告.md`；
- [x] 同步更新：各 stage 文档的「实现记录」回填；`docs/待解决问题.md` 相关条目（§2.1 已在 Stage 6 关闭）核对；
- [x] 整体 code review（执行规则：整体完成后统一 review + 最终报告，不分阶段审核）；每个 Stage 已各自单独 commit（执行规则核对）。

## 涉及文件

| 文件 | 动作 |
|---|---|
| `scripts/smoke_mvp6.sh` | 新建（7 步） |
| `.github/workflows/agent-readiness.yml` | 新建（门禁样例；无 CI 则样例随报告交付） |
| `docs/mvp6-stages/MVP6最终报告.md` | 新建 |
| 各 stage 文档「实现记录」 | 回填 |

## 接口 / 行为契约

### 验收标准（= 规划 §4 四条，逐条对应执行动作）
| # | 规划验收项 | 本 stage 执行动作 |
|---|---|---|
| 1 | 《agent-readiness-guide》§三 自检清单全过 | smoke 第 2 步 + audit Discovery/Access 层分数 |
| 2 | PAT + curl 完成"建库→传文档→查询"全链路；Claude Desktop 挂载 MCP 调 kb_query | smoke 第 5/6 步 + 真实 Claude Desktop 挂载实测记录 |
| 3 | 公网 ax audit 评分较基线量化提升 | 首扫基线 vs 复扫对比表 |
| 4 | pytest 全量绿、smoke 7 步 PASS、前端走查不回归 | pytest 记录 + smoke_mvp6.sh 输出 + 浏览器走查清单 |

### 最终报告模板（docs/mvp6-stages/MVP6最终报告.md）
```markdown
# MVP6 最终报告 — Agent Readiness 改造
> 日期 / 分支 / pytest 数量 / smoke 结果一览
## 1. 决策对照（D1~D10 逐条：决策内容 → 落地位置 → 与规划偏差）
## 2. 各 Stage 实现摘要（Stage 0~7 各一段 + 关键文件）
## 3. 测试清单（pytest 明细：既有 N + 新增 M；smoke 7 步输出）
## 4. Ora ax audit 前后对比（四层分数表 + 总分 + 基线日期/URL）
## 5. Agent 实用走查记录（PAT curl 全链路 / Claude Desktop MCP 挂载）
## 6. 遗留与 Backlog（未达标项 + 待解决问题.md 同步记录 + registry 注册评估）
```

## 测试计划

即任务清单本身——本 stage 是"测试与验收"的执行 stage：
1. `pytest`（conda env kb-saas，项目根）全量，记录 `N passed`；
2. `./scripts/dev.sh` 起服务 → `bash scripts/smoke_mvp6.sh http://localhost:8010` 7 步 PASS；
3. 部署公网 → `npx ax@0.20 audit <url>` 两次扫描间隔（修复回补后复扫）取终值；
4. 浏览器走查：登录 → 开发者页（Key 生成/吊销/MCP 片段）→ 问答 → 图谱 → 摘录收藏，确认既有功能无回归；
5. Claude Desktop 真机挂载：粘贴开发者页配置片段 → tools 出现 4 项 → kb_query 实答。

## 验收标准

- pytest 全量绿（数量 ≥ MVP5 收官 82 + MVP6 新增），无 skip 堆积；
- smoke_mvp6.sh 7 步 PASS（本地 + 公网各一轮）；
- `ax audit` 有可引用的前后对比表（总分与四层逐项）；
- CI 门禁样例可用（手动 workflow_dispatch 触发一次成功，或样例随报告交付并注明）；
- 《MVP6最终报告.md》成稿，决策对照无缺项（D1~D10 全覆盖）。

## 踩坑预留

- **先修后扫**：audit 首扫暴露的问题直接修（回溯对应 stage 文档的验收标准），不要在报告里解释缺陷——验收标尺是分数提升，不是缺陷清单长度；
- audit 扫的是公网 URL：**确认扫的是 prod 形态**（静态托管 + /docs 恢复 + JSON-LD 已注入），扫到 dev/localhost 形态的分数无意义；
- `--min-score` 初值别贪高：首次门禁 = 基线分数 + 安全余量（如基线 38 → 门禁 40），逐步上调；初值过高会让 CI 永远红、形同虚设；
- smoke 第 6 步 MCP 握手对 mcp SDK 客户端版本敏感：CI/脚本里固定 SDK 版本（与 requirements.lock.txt 一致）；
- 公网部署后 `/robots.txt` 的 Disallow 别误伤站点根（阶段 1 契约复查），否则 audit 的 Discovery 层可能被 robots 屏蔽直接失分；
- Claude Desktop 挂载实测需要真实公网 https（桌面端不连 http://localhost 的 server URL 时用隧道或公网部署——规划 §2 已注明本地无隧道工具，此项排在部署后）；
- 最终报告的"决策对照"以《MVP6规划.md》§6 原文为准逐条核对，**不得发明新决策**——实现中的偏离若构成事实决策，写进报告遗留节并提请用户确认，而不是悄悄改规划；
- 各 stage「实现记录」在报告成稿前逐个回填，报告引用其结论而非重复细节。

## 实现记录

- **pytest 全量**：124 passed（2026-12-15 全量复验，约 37s，无回归；MVP5 收官基线 82 + MVP6 新增 42——新文件 41 条 + test_query_contract.py 增补 1 条，逐文件明细见《MVP6最终报告.md》§3）
- **smoke 7 步**（`scripts/smoke_mvp6.sh` 新建；本地 2026-12-15 跑通，BASE=http://localhost:8001，7/7 PASS）：
  - 步骤 1：GET /health → 200；
  - 步骤 2：/llms.txt、/robots.txt（text/plain）、/sitemap.xml（application/xml）、/docs、/openapi.json（含 patBearer 安全方案）全 200；未知路径 → 404 统一 JSON（非 HTML 壳，假 200 复查过）；
  - 步骤 3：注册（@test-smoke.example.org 独立后缀）→ 登录 → 建库 → 上传 txt → 轮询 processed；
  - 步骤 4：SSE 事件 meta/citations/token/done 齐全，回答含引用（chunks=1），会话历史 user/assistant 完整且 assistant 带 citations 快照；
  - 步骤 5：API 创建只读 Key → curl `Bearer kb_…` 列库 200 → 写端点 403 INSUFFICIENT_SCOPE（details={scope, required}）→ 吊销后 401 UNAUTHORIZED；
  - 步骤 6：curl+JSON-RPC 对 POST /mcp initialize（serverInfo.name=kb-saas）→ tools/list 恰好 4 工具、无删除类 → 读写 PAT kb_query 返回非空答案带引用；
  - 步骤 7：POST /kb/{id}/query/job → 202 → 轮询 completed（answer 非空 + citations）→ 清理删库与吊销读写 PAT 均 204；
  - 实现要点：纯 curl+python3（不依赖 pytest 夹具）；验证码经 `EMAIL_CODE_DEBUG_PLAINTEXT=1` 落库回读（同 check_stage5_e2e.py 惯例）；每步失败即 exit 非零（set -euo pipefail）；步骤 4/6/7 真实生成各限 60s；临时资源测完自清理；
  - 已知 papercut（记录不改）：POST `/mcp`（无斜杠）被 mount 子 app redirect_slashes 回 307 → `/mcp/`；官方 SDK 客户端按规范跟随同源 307（保留方法+请求体），真实挂载不受影响，脚本以 `curl -L` 等价模拟。
- **CI 门禁样例**：`.github/workflows/agent-readiness.yml` 已落盘（stage 文档 YAML 原样 + 文件头注明"AUDIT_URL 需公网部署后配置"；仓库未启用 CI，样例随报告交付）。
- **audit 基线/终值**：（占位——公网部署后回填）
- **CI 首跑结果 / 报告链接**：（占位——主窗口回填）
- **用户决策项（2026-12-15，Stage 7 review 后补实施）**：
  - **轮询限流 30/min**：GET /queries/{job_id} 挂 `enforce_rate_limit(kind="poll", per_minute=rate_limit_poll_per_minute)`（config 新增 `RATE_LIMIT_POLL_PER_MINUTE=30`，.env.example 已补注释；rate_limit_window.kind 为自由 TEXT，poll 独立窗口与 query 提交限流同账本不同类）。顺序遵循仓库"参数级 404 不烧窗口"原则：非法 UUID / 非本人 job 一律 404 先行，归属校验通过才计限流；429 走全局 RateLimitError 处理器自动带 Retry-After/RateLimit-* 完整头族。端点 responses 补 429 声明、docstring 去掉"不限流"自述；error-codes.md RATE_LIMITED 触发场景补"查询结果轮询（poll）"。测试：test_query_job.py 新增 test_poll_rate_limit_429_headers（404 不烧窗口 → 200 计数 → 429 带完整头族 + 回滚语义）。
  - **MCP kb_query 续话令牌 conversation_id**（用户决策"方案 1"：工具入参/出参同名自洽，不叫 session_id）：inputSchema 增可选 `conversation_id`（Annotated+Field 描述"续话令牌：首次调用不传……"，不进 required），工具描述补续话说明。实现为工具层一层命名映射（入参 conversation_id → 服务层 session_id 参数名不动）：不传 = 新建会话（既有行为零变化，返回结构不变）；传值复用，不存在/非本人/不属于该 kb → ensure_session 归属校验 NotFoundError → _biz_result isError=true，code=NOT_FOUND 与 REST 404 语义一致。测试：test_mcp_server.py 新增 test_kb_query_conversation_continuation（两次调用同 conversation、第二轮注入第一轮历史、REST 可见完整两轮）与 test_kb_query_invalid_conversation_id（不存在/越权/非法格式 → NOT_FOUND）；test_tools_list_contract 补 conversation_id schema 类型化+描述断言。
  - **create_session 独立工具**：进 Backlog 不实现（conversation_id 续话令牌已覆盖 Agent 多轮诉求，无需额外建会话工具）。
