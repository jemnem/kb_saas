# 错误码表（API 契约）

> **契约约定**：`code` 是 API 契约，**一经对外发布不再改名**；新增 code 先进本表再进代码。
> 客户端（含 Agent）只靠 `code` 做程序化判断，`message` 面向人类、仅为稳定文案；
> OpenAPI 中所有错误响应统一引用 `ErrorEnvelope` schema（`{code, message, requestId, details?}`）。

统一错误结构（所有非 2xx 响应）：

```json
{"code": "RATE_LIMITED", "message": "…", "requestId": "…", "details": {"…": "…"}}
```

- `requestId` 可用于报障与日志检索（响应头 `x-request-id` 同值）；
- `details` 仅在非空时出现（资源 id、冲突字段名等非敏感上下文）；
- 堆栈与内部细节只进日志，绝不回显。

## 在册错误码

| code | HTTP status | 触发场景 | message 示例 | 客户端自愈动作 |
|---|---|---|---|---|
| `BAD_REQUEST` | 400 | 参数语义非法（文件名空/超限、提取不到文本、收藏超上限、来源消息已变化、查询内容空白、验证码无效等业务性拒绝） | `文件超过 10MB 上限` | 修正请求后重发；不可自动重试 |
| `UNAUTHORIZED` | 401 | 未携带令牌、令牌无效/过期/类型错误、账号已删除、登录凭据错误、刷新令牌无效或重放 | `邮箱或密码错误` / `缺少认证信息，请先登录` | 重新登录获取新令牌；access 过期走 `/auth/refresh` |
| `FORBIDDEN` | 403 | 已登录但越权：跨租户访问（统一 403 不回 404）、角色不足（如 member 建库）、租户 suspended/closed | `无权访问该知识库` / `权限不足` | 不重试；换账号或申请权限 |
| `INSUFFICIENT_SCOPE` | 403 | 凭证作用域不足：只读 PAT 调写端点（REST 或 MCP 写工具，如 kb_upload_document）、只读 PAT 管理 API Key | `当前令牌为只读作用域，无法执行该操作` | 不重试；改用 read_write Key 或 Web 登录态（JWT） |
| `NOT_FOUND` | 404 | 资源不存在或已删除（kb/文档/摘录/会话），含路由不存在与他人资源按不存在处理 | `知识库不存在` / `资源不存在` | 核对 id；列表接口重新拉取现状 |
| `CONFLICT` | 409 | 状态冲突：知识库重名、邮箱已注册、引擎正忙删除未完成 | `知识库名称「X」已存在` / `该邮箱已被注册` | 换名称/邮箱；引擎忙时按提示稍后重试 |
| `RATE_LIMITED` | 429 | ①分钟窗口限流（query 提交/upload 入库/查询结果轮询 poll）；②日配额用尽（usage_counter）；③邮件验证码频控（IP/60s 重发/每日上限） | `请求过于频繁，每分钟最多 10 次，请稍后再试` / `今日问答次数已达上限（100 次），请明天再试` | 见下方限流头族说明，按 `Retry-After` 退避重试 |
| `MODEL_CALL_FAILED` | 502 | 统一模型入口调用失败（超时/上游错误，不暴露上游细节） | `模型调用失败` | 幂等前提下可重试；持续失败报障附 requestId |
| `INTERNAL_ERROR` | 500 | 未处理异常兜底；邮件发送失败等未细分的内部错误 | `服务器内部错误，请稍后重试或联系管理员并附上 requestId` | 不宜立即重试；报障附 requestId |
| `VALIDATION_ERROR` | 422 | 请求体/查询参数未通过边界校验（Pydantic），`details` 数组给出逐字段 `field`/`msg` | `请求参数校验失败：query String should have at least 1 character` | 修正字段后重发；不可自动重试 |
| `HTTP_xxx`（动态） | xxx | 框架级 HTTP 错误（405 方法不允许等）。404 固定映射 `NOT_FOUND`，其余状态生成 `HTTP_{status}`（如 405 → `HTTP_405`） | `HTTP 方法不允许` | 修正请求方法/路径后重发 |

### `RATE_LIMITED` 响应头族（Agent 自愈依据）

429 响应带以下头（实现见 `errors.rate_limit_headers`）：

| 头 | 含义 | 分钟窗口 | 日配额 |
|---|---|---|---|
| `Retry-After` | 距可重试的秒数（RFC 7231 delta-seconds 整数） | 当前窗口剩余秒（60 − 已流逝） | 距次日 00:00（本地时区）秒数 |
| `RateLimit-Limit` | 命中的上限配置值 | per_minute | 当日上限 |
| `RateLimit-Remaining` | 本窗口剩余额度（被拒即 0） | 0 | 0 |
| `RateLimit-Reset` | 窗口重置秒数（默认等于 Retry-After） | 同 Retry-After | 同 Retry-After |

- 标准自愈闭环：**等待 `Retry-After` 秒后原样重试**（分钟窗口翻转 / 次日 0 点计数清零即恢复）；
- `per_minute` / 日上限配置 ≤ 0 表示不限流，不触发 429；
- 邮件验证码频控（`/auth/email/code`、`/auth/password/reset/code`）暂未携带窗口信息，
  该类 429 无 `Retry-After`，按文案人工退避（60s 重发间隔 / 次日重试）。

## 预留（未实现）

| code | HTTP status | 触发场景 | 说明 |
|---|---|---|---|
| `plan_limit_reached` | 403 | 付费分层准入：当前套餐不支持该功能/额度 | 规划决策 D10 预留，**未实现**。实现时收口在服务层（kb_service/doc_service），与 `quota_exceeded` 同族语义；命名自本表冻结 |
