# Stage 6 — 查询异步 job：202 + job_id 提交，后台生成完整回复落库，GET 轮询

> 拆自《MVP6规划.md》§3 Stage 6 行。决策依据：D5（异步 job 纳入 Stage 6，作为 SSE 断连问题的统一解法——研究文档 §3.3④"一鱼两吃"）。**一鱼两吃**：① Agent 得到轮询式查询出口；② 解决《docs/待解决问题.md》§2.1 SSE 断开后回答不完整（生成与推送解耦），完成后可关闭该条。Web 前端继续走 SSE 不变。

## 目标

1. 新增查询异步出口：提交 → **202 + job_id**，后台生成完整回复落库，`GET` 轮询取结果（Agent 友好，不再被迫消费 SSE）；
2. 生成与推送解耦：SSE 底层改为"订阅转发"——客户端断开只断转发、**不断生成**，服务端后台继续生成并完整落库（待解决问题 §2.1 的期望行为："下次访问该会话自动带上完整历史"）；
3. 孤儿生成任务有明确收尾（失败状态、重启扫尾）。

## 前置知识

- **现状**（routers/query.py + query_service.py）：SSE 流式问答；客户端断开 → uvicorn 取消流生成器 → LLM 生成立即中断，assistant 只落已产出的截断部分（CancelledError/GeneratorExit 分支）；user 消息开流即落库——存在"孤儿 user 消息 + 半截 assistant"的历史体验问题；
- **解耦模型**（待解决 §2.1 方案方向）：LLM 消费移入独立后台任务攒全量落库；SSE 仅作"订阅转发"层——本 stage 落地为其产物化：后台任务 = **query job**；
- **进程内订阅**：单节点部署（D7 同进程前提），job 的进度经进程内 `asyncio.Queue` 转发给 SSE；重启后队列丢失属可接受边界（轮询通道仍可查 job 终态）——多节点是未来命题，不在本期；
- **migration 编号顺延**：Stage 3 用了 012，本 stage 用 **013**；
- **配额语义**："请求开始即计"（宁严勿松）沿用——**提交 job 时**就完成 enforce_rate_limit + check_and_consume（失败不退，LLM 花费已发生的语义一致）；429 响应带 Stage 2 头族；
- **会话归属**：复用 `ensure_session` 语义（真实 conversation_session.id，提问带不存在/非本人 session_id → 404）。

## 任务清单（checkbox）

### 数据层
- [ ] `migrations/013_query_job.sql`：建 `query_job` 表（见契约节 DDL）+ `migrations/down/` 回滚脚本；
- [ ] 新建 `src/app/repos/query_job_repo.py`：`create` / `get`（校验归属）/ `mark_running` / `mark_completed` / `mark_failed` / `fail_stale`（重启扫尾）。

### 异步 job 出口
- [ ] `routers/query.py` 新增：
  - `POST /kb/{kb_id}/query/job`：鉴权（JWT/PAT）→ kb 归属校验 → enforce_rate_limit(query) → check_and_consume(query)（**提交即计**）→ ensure_session + user 消息落库 → 建 job 行（pending）→ `asyncio.create_task` 后台生成 → 202 `{job_id, status:"pending", conversation_id}`；
  - `GET /queries/{job_id}`：按 job 归属校验（非本人/不存在 → 404）→ 200 `{job_id, status, conversation_id, answer?, citations?, error?}`（completed 才带 answer/citations；failed 带 error；pending/running 只带状态）；
- [ ] 后台生成任务（服务层 `query_service.run_job` 或独立 `job_service.py`）：
  - mark_running → 两段式管线（citations 检索 + 生成聚合全量）→ user/assistant 完整消息 + citations 快照落库（与现有 SSE 正常路径同构）→ mark_completed；
  - 任何异常 → mark_failed(error)（assistant 不落或按现有异常分支语义），日志 warning 带 job_id/requestId；
  - **task 引用必须持有**（模块级/注册表 set，done callback 移除并兜异常日志）——裸 `create_task` 会被 GC 中途取消；
- [ ] 启动扫尾：lifespan 启动段 `fail_stale`——`UPDATE ... SET status='failed', error='服务重启，任务中断' WHERE status IN ('pending','running')`（防永久 running 僵尸）。

### SSE 解耦（待解决 §2.1 落地）
- [ ] 进程内 job 进程表：`{job_id: asyncio.Queue}`（创建于提交时；SSE handler 与后台任务共享）；
- [ ] 现有 `POST /kb/{kb_id}/query`（SSE）重构为**订阅转发**：提交逻辑与异步出口共用（建 job + 后台任务），SSE handler 从队列消费 token/citations/end 事件逐条转发给客户端——**SSE 契约（事件类型与顺序）不变，Web 前端零改动**；
- [ ] 客户端断开处理改写：断开 → 仅退出转发循环（队列继续由后台任务填充直至完成）→ **生成不再中断**；删除现有"断开保存截断回复"分支（CancelledError/GeneratorExit 的截断落库语义作废）；
- [ ] SSE 契约向后兼容自检：meta → citations → token* → end 事件序列与引用（tests/integration/test_query_contract.py）回归不破。

### 文档收尾
- [ ] 《docs/待解决问题.md》：§2.1 按"解决后标记 ✅ 并注明方案与日期"惯例更新为已解决（方案 = 异步 job 管线 + SSE 订阅转发；日期）；§3.4 Backlog 总表"SSE 生成与推送解耦"行同步标记；
- [ ] 实现记录回填本文件。

## 涉及文件

| 文件 | 动作 |
|---|---|
| `migrations/013_query_job.sql`（+ down） | 新建 |
| `src/app/repos/query_job_repo.py` | 新建 |
| `src/app/services/query_service.py`（或新建 job_service.py） | 后台生成管线 + 进程表 + 订阅源 |
| `src/app/routers/query.py` | job 两端点 + SSE 重构为订阅转发 |
| `src/app/main.py` | lifespan 启动扫尾（fail_stale） |
| `docs/待解决问题.md` | §2.1 / §3.4 关闭标记 |
| `tests/integration/test_query_job.py`、`test_query_contract.py`（回归） | 新建 / 修订 |

## 接口 / 行为契约

### query_job 表（migration 013）
```sql
CREATE TABLE query_job (
    id                uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id         uuid        NOT NULL,
    user_id           uuid        NOT NULL,
    kb_id             uuid        NOT NULL,
    conversation_id   uuid        NOT NULL,   -- 会话行（沿用 ensure_session 产物）
    assistant_message_id uuid,                -- completed 后回填，轮询取结果的数据源
    status            text        NOT NULL DEFAULT 'pending'
                      CHECK (status IN ('pending', 'running', 'completed', 'failed')),
    error             text,
    created_at        timestamptz NOT NULL DEFAULT now(),
    started_at        timestamptz,
    finished_at       timestamptz
);
CREATE INDEX idx_query_job_user ON query_job(user_id, created_at DESC);
CREATE INDEX idx_query_job_status ON query_job(status) WHERE status IN ('pending', 'running');
```
（结果正文不复制进 job 表：answer/citations 从 conversation_message 读——单一事实来源，与 Web 会话历史天然一致。）

### 端点契约
| 方法/路径 | 请求 | 响应 |
|---|---|---|
| `POST /kb/{kb_id}/query/job` | body 与现有 QueryIn 同构（query/session_id/检索参数） | **202** `{job_id, status:"pending", conversation_id}`；限流/配额超限 429（带 Retry-After/RateLimit 头族）；kb 404/403；session 404 |
| `GET /queries/{job_id}` | — | 200 `{job_id, status, conversation_id}` + completed：`answer`、`citations`；failed：`error`；非本人/不存在 → 404 |

### 状态机与解耦行为
| 场景 | 行为 |
|---|---|
| pending → running → completed | 后台任务推进；assistant 完整消息 + citations 快照落库，`assistant_message_id` 回填 |
| 生成失败 | status=failed + error（user 消息已落，与现状"孤儿 user 消息属预期"一致） |
| **SSE 客户端断开** | 仅转发停止；后台任务继续 → completed；下次访问该会话历史含**完整**回答（§2.1 期望达成） |
| 服务重启（有 pending/running job） | 启动扫尾统一置 failed + "服务重启，任务中断"；不留僵尸 |
| 轮询已完成的 job | 结果幂等返回（读消息表） |

## 测试计划

`tests/integration/test_query_job.py`：
1. 提交：202 + job_id + pending；限流/配额 429 带头族（Stage 2 契约回归）；kb 越权 403、session 404；
2. 轮询：pending → running → completed 转移；completed 响应 answer 非空、citations 结构存在；
3. 落库完整性：completed 后会话历史（list_messages）含**完整** assistant 消息 + citations 快照（不截断）；
4. failed 路径：mock 生成异常 → failed + error；轮询不 500；
5. **SSE 断连**：发起 SSE → 读取若干 token 后主动断开 → 等待后台任务 → job completed、消息完整（待解决 §2.1 的回归锁）；
6. SSE 正常路径回归：不断开时事件序列/契约与重构前一致（test_query_contract.py 全绿）；
7. 归属隔离：他人 job_id → 404；他人 kb → 403；
8. 重启扫尾：构造 running 行 → 调 fail_stale → failed + error 文案；
9. 配额计费位置：提交即计（提交后立即失败也不退，断言 usage_counter 已 +1）。

## 验收标准

- 上述 9 条 pytest 全绿；既有全量 pytest 无回归（含 MCP 路径——Stage 4 的 kb_query 复用管线不受影响，若其改走 job 通道需保持工具契约不变）；
- **Agent 实用验收**：curl 提交 → 按 2~5s 间隔轮询 → 拿到完整 answer + citations（全链路无需 SSE 客户端）；
- **Web 体验验收**：浏览器问答页功能走查不回归；实测"提问后立刻关闭页面 → 重新打开同会话 → 回答完整"（§2.1 期望行为）；
- 《docs/待解决问题.md》§2.1 已标记解决并注明方案与日期；
- 限流头族在 job 提交路径与 SSE 路径行为一致（429 带头）。

## 踩坑预留

- **裸 `asyncio.create_task` 会被 GC**：必须持有引用（集合 + done callback 清理），否则长生成任务中途消失且无日志——这是 asyncio 最经典静默坑；
- **断开语义反转**：重构后 `CancelledError`/`GeneratorExit` 只属于"转发层断开"，绝不能再触发落库截断分支；后台任务的异常分支独立于转发层——两套 try/except 边界要在代码结构上分开，混在一起必然写错；
- 队列积压：客户端断开后无人消费队列，后台任务 `put` 会阻塞吗——用无界队列或 `put_nowait`（转发层断开不能反压生成层）；
- 进程表泄漏：job 完成后队列要从进程表移除（done callback 里清），防长驻内存增长；
- 轮询结果读取路径要处理"completed 但消息尚未可见"——assistant 落库与 mark_completed 放**同一事务**，避免中间态；
- `date.today()` 式时区问题不存在于本表（只有 timestamptz），但日配额计费仍发生在提交时——跨天边界提交的 job 计入提交日额度（语义简单优先）；
- SSE 事件契约是 Web 前端的隐式协议：重构后事件顺序（meta → citations → token → end）与字段名一字不改，靠 test_query_contract.py 锁住；
- 单节点边界：重启丢队列只影响"正在转发的 SSE 连接"（客户端可重试），job 终态以 PG 为准——不要为此引入 Redis/外部队列（规模触发条件见《待解决问题》§1.2 的分级惯例）；
- Stage 4 的 MCP kb_query 与本管线共用生成代码：改管线签名时同步检查 MCP 工具层透传（服务层包装漏透传是历史踩坑——MVP3 stage-1 有先例）。

## 实现记录

（2026-12-15 执行完毕，以下为回填）

### 最终结构

**job 管线**（`services/query_service.py`，未单独建 job_service——管线与生成代码同文件内聚）：

- 提交共用段 `submit_query_job()`：`build_context`（ensure_session，参数级 404 挡在配额前，与 SSE 路径历史行为一致）→ `check_and_consume`（**提交即计**）→ user 消息落库 → `query_job_repo.create`（pending）→ `create_task` 后台生成。分钟限流（`enforce_rate_limit`）留在路由层，两条出口共用 `_gate_and_submit()`；
- 后台任务 `run_job()`：mark_running → 两段式管线（`retrieve_citations` + `stream_answer` 复用）→ 逐 token/citations 喂队列 → **assistant 落库与 mark_completed 同一事务**（`pool.acquire + conn.transaction`，`conversation_repo.save_message` 改为可传 Connection 且返回消息 id——MCP/REST 现有调用点签名兼容）→ done 事件。异常分支独立于转发层：`except Exception` → mark_failed（assistant 不落，孤儿 user 消息属预期）+ error 事件；`CancelledError` 是 BaseException 天然不被接——停机取消时 job 停 running，交给重启扫尾；
- **task 引用持有**：模块级 `_job_tasks: set` + `_job_queues: dict[job_id, Queue]`（进程订阅表）；done callback（`functools.partial`）做三件事：移除任务引用、清进程表、兜异常日志 + None 哨兵入队（防转发循环悬挂）。队列无界 + `put_nowait`——断开不反压生成层；
- 状态机与单表：migration 013 建 `query_job`（DDL 照契约，**故意不加外键**——会话中途删除时 job 仍能走到 failed 终态）；轮询结果 `GET /queries/{job_id}` 经 `LEFT JOIN conversation_message` 读正文（单一事实来源），归属 tenant+user 过滤，非本人/非法 UUID → 404。轮询端点在顶层命名空间（不入 /kb 前缀，Agent 凭 job_id 取结果），只读 PAT 可用。

### SSE 订阅转发形态

`routers/query.py` 的 `query_kb` 重构后仅剩：共用提交段 + 一个转发生成器（`yield meta` → 循环 `await queue.get()` 逐事件 `_sse()` 转发，done/error 终止）。**刻意零 try/except**——取消发生在 `queue.get()`，原样上抛即"仅退出转发"；旧的"断开保存截断回复"分支（CancelledError/GeneratorExit 落库）整体删除。事件契约一字不改：`meta → citations → token* → done`（蓝本所写 "end" 实际契约是 `done`，前端 chat.ts 锁定，未改）。

### 测试与实测记录

- `tests/integration/test_query_job.py` 新增 10 用例覆盖测试计划 9 条（生成段全 mock 不烧 LLM；pending/running 用双闸门确定性观察；断连测试用**真实 uvicorn**（lifespan="off" 复用 app_runtime 资源）——httpx ASGITransport 会缓冲完整响应体无法模拟中途断开，真端口真 TCP FIN 才能锁住"转发取消、后台存活"）；`test_query_contract.py` 增补 SSE 事件序列契约锁（meta→citations→token×N→done + 字段名 + 落库断言）；
- **全量 pytest：121 passed**（基线 110 + 新增 11，零回归；含 MCP kb_query 路径——`collect_answer` 复用 `retrieve_citations/stream_answer` 未改签名，工具契约不变）；
- **curl 实用验收**（8000 被占用，起于 8001；真实 JWT，`RATE_LIMIT_QUERY_PER_MINUTE=1` 压低配置）：真实引擎上传文档 processed → `POST /kb/{kb_id}/query/job` 得 **202** `{job_id, status:"pending", conversation_id}` → 同窗口第二次提交 **429** 带 `Retry-After: 48 / RateLimit-Reset: 48 / RateLimit-Limit: 1 / RateLimit-Remaining: 0` + `RATE_LIMITED` body → 每 3s 轮询 `GET /queries/{job_id}` 约 12s 后 **completed**，answer 事实正确（87 摄氏度/青鸾实验室/2049）+ citations（1 chunk + 6 entities + 5 relationships），全链路零 SSE 客户端；会话历史接口回放 user+assistant（citations 有）——§2.1 期望行为在真实服务端达成。测后进程已 kill；
- 断连实测（pytest 内，真实 uvicorn + 真断连）：SSE 读 3/30 个 token 后断开 → job 继续 → completed，历史回答完整 30 片全文；
- **《docs/待解决问题.md》关闭记录**：§2.1 标记 ✅（方案 = 查询异步 job + SSE 订阅转发，2026-12-15）；§3.4 总表"SSE 生成与推送解耦"行同步标记，"多模型分阶段路由"行前置依赖注记解除。

### 偏差点（与蓝本文字的差异，均为有意决策）

1. **提交顺序**：蓝本任务清单写 "enforce_rate_limit → check_and_consume → ensure_session"；实现保持限流 → ensure_session → 配额（沿用 Stage 5 代码注释的既定原则"参数级 404/422 不烧配额"，`test_rate_limit_headers` 的 404-耗窗口 trick 也依赖限流先行的顺序）；
2. **失败路径 assistant 不落**：现有 SSE 异常分支会存已产出部分，job 化后按蓝本"mark_failed（assistant 不落）"执行——failed 语义 = 本轮未产出，重试即可；
3. **SSE 终止事件名**：蓝本写作 "end"，实际契约（前端/路由既有）为 `done`，一字不改原则优先。
