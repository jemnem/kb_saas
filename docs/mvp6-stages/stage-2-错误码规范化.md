# Stage 2 — 错误码规范化：429 限流头 + OpenAPI 错误 schema + 错误码表

> 拆自《MVP6规划.md》§3 Stage 2 行（"改动集中在 errors.py / ratelimit.py / 各 router 声明"）。决策依据：D9（补错误 schema 是 `/openapi.json` 公开策略的配套——"安全边界在鉴权/限流/配额而非文档保密"）；D10（错误码表预留 `plan_limit_reached` 语义化条目，付费分层本身不在 MVP6 范围）。对应 Ora Usability 层"Agent 能凭错误自愈"。

## 目标

1. `RateLimitError` 全链路补 `Retry-After` + RFC RateLimit 响应头族（复用 PG 窗口限流的窗口信息），Agent 拿到 429 就知道**等多久、还剩多少额度**；
2. 错误响应统一挂 typed schema 进 OpenAPI（沿用现有 `{code, message, requestId, details}` 结构，参考 RFC 9457 精神，不换结构）；
3. 错误码表固化成文档（`docs/error-codes.md`），错误码自此是"一经对外发布不再改名"的契约。

## 前置知识

- **现状**：`errors.py` 的 `AppError` 体系（code/status 类属性）+ 四类全局异常处理器统一出 `{code, message, requestId, details?}`；`RateLimitError(code="RATE_LIMITED", status=429)` 目前**不带任何窗口信息**；`JSONResponse` 未传 headers；
- **限流的两条 429 来源**（都要补头）：
  1. `ratelimit.py` 分钟窗口：`enforce_rate_limit(pool, tenant_id, kind, per_minute)`，PG 固定分钟窗口（`date_trunc('minute', now())` 对齐），超限抛 RateLimitError；
  2. `quota_service.py` 日配额：`check_and_consume`，`usage_counter` 按 (tenant, day, kind, user) 计数，超日上限抛 RateLimitError；
  - 接线点：`routers/documents.py`（上传）与 `routers/query.py`（问答）各一处 enforce_rate_limit + check_and_consume；
- **RFC RateLimit 头族**（draft-ietf-httpapi-ratelimit 一族，未转正的草案头，Agent 生态已广泛解析）：`RateLimit-Limit` / `RateLimit-Remaining` / `RateLimit-Reset`；`Retry-After` 是 RFC 7231 标准头（delta-seconds 整数秒形式，客户端兼容性最好）；
- **窗口信息可得性**：分钟窗口的 `window_start` 可由 `RETURNING` 子句带出（当前只 `RETURNING count`）；日配额的 reset 就是"距次日 0 点秒数"（与 `date.today()` 同源的本地时区）。

## 任务清单（checkbox）

### RateLimitError 携带窗口信息
- [ ] `errors.py`：`RateLimitError.__init__` 增可选关键字参数 `retry_after: int | None`、`limit: int | None`、`remaining: int = 0`——存为实例属性，`to_dict()` 结构**不变**（窗口信息走响应头，不进 body；details 保持留给非敏感上下文）；
- [ ] `errors.py`：新增 `rate_limit_headers(exc: RateLimitError) -> dict[str, str]`——产出 `Retry-After`（retry_after，None 时不生成该头）、`RateLimit-Limit`、`RateLimit-Remaining`、`RateLimit-Reset`（默认等于 retry_after）；
- [ ] `ratelimit.py`：超限分支计算窗口信息——SQL `RETURNING count, window_start`；`retry_after = 60 - int((now_utc - window_start).total_seconds())`（`window_start` 是 DB 的 `date_trunc('minute', now())`，带时区，直接相减不猜时区）；`limit=per_minute`；抛 `RateLimitError(..., retry_after=..., limit=...)`；
- [ ] `quota_service.py`：超日配额分支——`retry_after = 距次日 00:00（本地时区）秒数`、`limit=当日上限`；抛带参 RateLimitError；
- [ ] `errors.py` 异常处理器：`handle_app_error` 内对 `RateLimitError` 分支 `JSONResponse(status_code=..., content=..., headers=rate_limit_headers(exc))`；**其他错误一律不加限流头**。

### OpenAPI 错误 schema
- [ ] `errors.py`：定义 `ErrorEnvelope(BaseModel)`——`code: str`、`message: str`、`requestId: str`、`details: Any | None = None`（与响应体实际结构一致）；
- [ ] 新增 helper `err_responses(*statuses) -> dict`：按状态码生成 `{status: {"description": ..., "model": ErrorEnvelope}}`，供 router 的 `responses=` 复用（避免每个端点手写全表）；
- [ ] 各 router 的 `responses=` 补声明（至少）：
  - 全量端点：422（VALIDATION_ERROR）；
  - 认证相关（auth/所有需登录端点）：401、403；
  - 资源类（kb/documents/excerpts/query/graph）：404、409（有冲突语义的端点）；
  - 模型消耗类（query 提问、documents 上传）：**429 必挂**；
  - 说明：securitySchemes（PAT Bearer）随 Stage 3 PAT 落地时一并补进 OpenAPI，本 stage 不做。

### 错误码表固化
- [ ] 新建 `docs/error-codes.md`：表列 = code / HTTP status / 触发场景 / message 示例 / 客户端自愈动作；首版收录现有全部 code（BAD_REQUEST / UNAUTHORIZED / FORBIDDEN / NOT_FOUND / CONFLICT / RATE_LIMITED / MODEL_CALL_FAILED / INTERNAL_ERROR / VALIDATION_ERROR / HTTP_xxx），`RATE_LIMITED` 行写明限流头族语义；
- [ ] 增"预留"小节：`plan_limit_reached`（403，付费分层准入，D10——**预留未实现**，实现时收口在服务层 kb_service/doc_service，与 `quota_exceeded` 同族语义）；
- [ ] 文档头部约定："code 是 API 契约，一经对外发布不再改名；新增 code 先进本表再进代码"。

## 涉及文件

| 文件 | 动作 |
|---|---|
| `src/app/errors.py` | RateLimitError 扩参 + rate_limit_headers + ErrorEnvelope + err_responses |
| `src/app/ratelimit.py` | RETURNING window_start、抛参 |
| `src/app/services/quota_service.py` | 日配额抛参 |
| `src/app/routers/{auth,kb,documents,excerpts,query,graph}.py` | responses 声明 |
| `docs/error-codes.md` | 新建 |
| `tests/integration/test_rate_limit_headers.py`（或并入既有限流测试文件） | 新建 |

## 接口 / 行为契约

### 429 响应（分钟窗口触发示例）
```http
HTTP/1.1 429 Too Many Requests
Retry-After: 23
RateLimit-Limit: 10
RateLimit-Remaining: 0
RateLimit-Reset: 23

{"code":"RATE_LIMITED","message":"请求过于频繁，每分钟最多 10 次，请稍后再试","requestId":"..."}
```

| 场景 | Retry-After | RateLimit-Limit | RateLimit-Remaining | RateLimit-Reset |
|---|---|---|---|---|
| 分钟窗口（ratelimit.py） | 当前窗口剩余秒（60 - 已流逝） | per_minute 配置值 | 0 | 同 Retry-After |
| 日配额（quota_service.py） | 距次日 0 点秒数 | 当日上限配置值 | 0 | 同 Retry-After |
| per_minute/日上限 ≤ 0（不限） | 不触发 429，无头 | — | — | — |

- 非 429 响应**绝不**出现上述四个头；
- body 结构与既有统一错误结构完全一致（不新增字段、不改字段名）；
- `/openapi.json` 中 4xx/5xx 响应引用 `ErrorEnvelope` schema（`$ref`）。

## 测试计划

pytest（新增 `tests/integration/test_rate_limit_headers.py`，复用现有限流测试的构造方式）：
1. 分钟窗口：把 `RATE_LIMIT_*_PER_MINUTE` 压到 1，连续两次调用 → 第二次 429，断言四个头：`Retry-After` 为 1~60 整数、`RateLimit-Limit` = 配置值、`RateLimit-Remaining` = "0"、`RateLimit-Reset` 存在；
2. 日配额：`QUOTA_*_PER_DAY` 压到 1 → 第二次 429 带 `Retry-After` > 0 且 ≤ 86400；
3. body 结构回归：429 的 JSON 仍是 `{code, message, requestId}`，`code == "RATE_LIMITED"`；
4. 非 429 错误（401/404）响应头**不含** Retry-After / RateLimit-*；
5. 被拒请求不消耗计数（回滚语义回归，沿用既有断言）；
6. `/openapi.json` 断言：query 上传等端点的 429 响应有 `$ref` 到 ErrorEnvelope；422 schema 存在；
7. ErrorEnvelope 字段名与实际响应体逐一对照（防 schema 与实现漂移）。

## 验收标准

- 上述 7 条 pytest 全绿；既有全量 pytest 无回归；
- 手工 curl 打爆限流实测：`curl -i` 可见完整头族，用 `sleep $(Retry-After)` 后重试成功（自愈闭环演示）；
- `docs/error-codes.md` 覆盖代码中全部 `code` 字符串（grep 交叉核对，无漏网 code）；
- `/docs` Swagger UI 中错误响应显示为可展开的 ErrorEnvelope 模型。

## 踩坑预留

- **时区/时钟源**：`retry_after` 用 SQL 带回的 `window_start`（DB 时区 aware）与 DB/应用一致时钟相减，别在应用侧自造 `epoch % 60` ——PG `now()` 的时区与服务器不一致时会算出负数或翻倍；
- 日配额的 reset 与 `usage_counter.day = date.today()` 必须同源（本地时区次日 0 点），否则"明天再试"与计数翻转差几小时；
- `Retry-After` 用 delta-seconds 整数（不要用 HTTP-date 形式——Agent 客户端解析兼容性差）；
- headers 计算在 `raise` 之前完成：429 随事务回滚抛出，回滚后再查窗口就取不到了；
- 异常处理器只给 RateLimitError 分支加头——挂在 `handle_unexpected_error` 或 404 分支上属于语义污染；
- `RETURNING count, window_start` 改动后，`count == 1` 的过期行清理分支不要误动（同一条 SQL 内）；
- 错误码表一旦发出就冻结命名：本 stage 定下的 code 字符串，Stage 3~6 只能新增不能改名（含 Stage 4 MCP 工具错误里复用 `RATE_LIMITED`）。

## 实现记录

（2026-12-15 回填）

**实际头族取值（curl 实测，8000 被占故起在 8001，压低配置打爆）**

分钟窗口（RATE_LIMIT_QUERY_PER_MINUTE=1）：

```http
HTTP/1.1 429 Too Many Requests
retry-after: 28
ratelimit-reset: 28
ratelimit-limit: 1
ratelimit-remaining: 0

{"code":"RATE_LIMITED","message":"请求过于频繁，每分钟最多 1 次，请稍后再试","requestId":"..."}
```

日配额（QUOTA_QUERY_PER_DAY=1，本地 12:50:53 CST 触发）：

```http
HTTP/1.1 429 Too Many Requests
retry-after: 40147      # 距次日 00:00 本地时区精确吻合（11h09m07s）
ratelimit-reset: 40147
ratelimit-limit: 1
ratelimit-remaining: 0

{"code":"RATE_LIMITED","message":"今日问答次数已达上限（1 次），请明天再试","requestId":"..."}
```

自愈闭环：按 `Retry-After=28` 等待后重试同一端点 → 200 + 完整 SSE 流
（meta → token → done），窗口翻转放行。401/404 响应实测无任何限流头。

**pytest**：全量 `93 passed`（基线 88 + 新增 5 条，见
`tests/integration/test_rate_limit_headers.py`，覆盖测试计划 7 条：分钟窗口
四头 / 日配额 Retry-After / body 结构回归 / 非 429 无限流头 / 回滚语义 /
openapi $ref / ErrorEnvelope 字段逐一对照）。

**error-codes.md 首版收录清单**（grep 交叉核对代码全部 code 字符串，无漏网）：
`BAD_REQUEST` / `UNAUTHORIZED` / `FORBIDDEN` / `NOT_FOUND` / `CONFLICT` /
`RATE_LIMITED`（含限流头族语义） / `MODEL_CALL_FAILED` / `INTERNAL_ERROR` /
`VALIDATION_ERROR` / `HTTP_xxx`（动态，404 固定映射 NOT_FOUND，其余生成
`HTTP_{status}`，如 405）；预留小节 `plan_limit_reached`（403，D10 未实现）。

**偏差点**

1. 422 声明挂在"有入参校验的端点"（body/query 校验）而非字面"全量端点"——
   无任何可校验参数的端点（GET /auth/me、GET /kb 等）422 不可达，不声明以免
   文档与实现不符；
2. 邮件验证码频控（email_code_service）的 429 不在本 stage 两处抛点清单内，
   未带窗口信息：该类 429 只有 `RateLimit-Remaining: 0`，无 Retry-After/
   Limit/Reset（error-codes.md 已注明按文案人工退避）；
3. `rate_limit_headers` 对缺窗口信息的限流只生成有值的头，`RateLimit-Remaining`
   恒生成（默认 0）；分钟窗口 `retry_after` 加 `max(0, …)` 防 DB/应用时钟小
   偏差算出负数；
4. 分钟窗口打满测试用"首次 404 消耗窗口计数"的 trick（enforce 独立事务先提交，
   后续 404 不回滚它），不烧 LLM；日配额沿用 test_flow 的写账本方式。
