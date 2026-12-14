# Stage 2 — 接口层：发码 / 注册 / 登录改造 + pytest

> 拆自《MVP4功能设计方案.md》§5/§6。决策依据：D1（登录=邮箱+密码）、D4（两步式注册）、§6 安全参数表。

### 阶段目标
`POST /auth/email/code`、`POST /auth/register` 上线；`/auth/login` 标识换成邮箱；验证码全生命周期安全策略落地；pytest 覆盖全链路（不烧 LLM、不真发信——测试环境 SMTP 留空走 mock 或 monkeypatch email_sender）。

### 前置知识
- IP 限流复用 PG 窗口表（query/upload 同款机制），新增 `type='email_code'`；
- 验证码哈希复用 `auth/jwt.py` 的 `hash_refresh_token`（SHA-256）——同一把哈希刀，语义一致；
- 测试库 kb_saas_test 会话级重建会自动应用 migration 011。

### 🔧 具体任务
1. **services/email_code_service.py 新建**（验证码业务编排）：
   - `send_register_code(pool, email, client_ip) -> None`：
     - IP 限频检查（窗口表 email_code 类型，RATE_LIMIT_EMAIL_CODE_PER_MINUTE）→ 超 → 429；
     - 每日上限检查（count_sent_today ≥ EMAIL_CODE_DAILY_LIMIT）→ 429；
     - **防枚举**：先查 `get_user_by_email`——已注册则**直接返回 200 不发码**（消耗一次频控额度，避免探测者用「是否收到邮件」侧信道）；
     - 60s 重发间隔：最近一封 created_at 距今 < EMAIL_CODE_RESEND_SECONDS → 429；
     - 生成 6 位数字码（secrets，`%06d` 保前导零）→ 哈希 → insert_code → `email_sender.send_email(...)` 发 HTML 模板邮件；
     - 发信失败（EmailSendError）→ 抛 500 统一文案（已落库的码可留待重发窗口内复用？不——发信失败即整体失败，行已作废旧码，用户重发即可，简单优于聪明）；
   - `verify_register_code(pool, email, code) -> row_id`：get_active_code → 无 → 400「验证码错误或已失效」；过期 → invalidate + 400；哈希比对错 → bump_attempts，满 EMAIL_CODE_MAX_ATTEMPTS → invalidate，400；对 → 返回 row_id（不消费，消费放注册事务里）；
   - `register(pool, email, code, username, password) -> user`：verify → 单事务内 consume_code + create_user_with_tenant（邮箱撞唯一约束 → 409「该邮箱已被注册」）；
2. **routers/auth.py 改造**：
   - 新增 `POST /auth/email/code`（body `{email: EmailStr}`；429 统一文案「发送过于频繁，请稍后再试」）；
   - `RegisterIn` 重写为 `{email, code(6位数字 pattern), username(3-32 昵称), password(8-64)}`，路由 201 返回 TokenPairOut（注册即登录，复用 `_issue_tokens` + refresh cookie）；
   - `LoginIn` 改 `{email, password}`，查库换 `get_user_by_email`，401 文案「邮箱或密码错误」，dummy hash 时序对齐保留；
   - 错误映射：验证码类 400（新建 `errors.py` 已有 CodeError? 若无用BadRequestError）、邮箱重复 409、频控 429；
3. **邮件模板**：`services/email_code_service.py` 内联简洁 HTML（验证码大字号 + 10 分钟有效期 + 非本人操作请忽略），发件人走 `SMTP_SENDER`（no_reply@email.rustybrain.top）；
4. **pytest**（`tests/integration/test_email_register.py` + 单测）：
   - 发码 happy path：mock email_sender 捕获验证码 → 行存在、哈希非明文；
   - 防枚举：已注册邮箱发码 → 200 且**未**插行未发信；
   - 60s 重发 → 429；每日上限 → 429；IP 限频 → 429；
   - 注册 happy path：用捕获的码注册 → 201 + 令牌对 + users 行存在 + 验证码行 consumed；
   - 错码 ×5 后正确码也 400；过期码 400；重放已消费码 400；
   - 409 邮箱重复；登录新接口 happy/401；
   - 时序对齐回归：不存在邮箱登录耗时与密码错同量级（宽松断言即可）；
   - 测试不真发信：monkeypatch `email_code_service.send_email`（或 SMTP 留空走 mock 通道，取日志码不便——统一 monkeypatch 捕获参数）。

### 边界场景（必须覆盖）
| 场景 | 处理 |
|---|---|
| 验证码含前导零（如 042117） | `%06d` 生成 + pattern 6 位数字，前后端一致 |
| 发信 SMTP 挂了 | 500 统一文案「邮件发送失败，请稍后重试」，不泄露底层错误 |
| 同一邮箱并发注册 | 唯一约束兜底 → 409，事务回滚不残留已消费验证码？——消费与建用户同事务，回滚一并回滚 ✅ |
| 注册时邮箱大小写 | EmailStr 不归一化（飞书地址本身小写）；`email.lower()` 落库前统一小写，防 Foo@ 与 foo@ 撞 UNIQUE 语义混乱 |
| code 传非 6 位 | 422 |

### 需要实现的文件
`src/app/services/email_code_service.py`、`src/app/routers/auth.py`、`src/app/repos/email_verification_repo.py`（Stage 1 已建）、`src/app/errors.py`（补 BadRequestError 如缺）、`tests/integration/test_email_register.py`、`tests/unit/`。

### ✅ 验证方式
pytest 全量绿（数量只增不减）；手动 curl 走一遍发码（真实发到 QQ 邮箱）→ 注册 → 登录；`tests/check_stage5_e2e.py` 等既有 check 脚本不回归。

### 常见坑
- **验证码比对必须用 `secrets.compare_digest`**，不用 ==（防时序侧信道）；
- 防枚举分支**不要**跳过频控检查，否则已注册邮箱可被用来精确探测频控边界；
- consume 与建用户必须同一事务——分开则唯一约束冲突后验证码被白白烧掉；
- LoginIn.email 用 EmailStr 校验，别沿用 username 的 pattern；
- 测试里 60s 重发间隔别真睡 60s——把 created_at 直改库或注入时钟偏移。

---

## 执行记录（2026-12-14）

1. **发信同步阻塞问题**：`email_sender.send_email` 是 smtplib 同步实现（15s 超时），服务层用 `asyncio.to_thread` 包裹，避免卡死事件循环。
2. **事务边界落地**：user_repo 新增 `create_user_with_tenant_conn(conn)`、验证码仓储新增 `consume_code_conn(conn)`——pool 级包装函数保留；注册事务「消费码 + 建租户 + 建用户」同一连接同一事务，唯一约束冲突回滚后码未烧（有测试断言 consumed_at 回到 NULL）。
3. **新增 `debug_plaintext` 列**（migration 011 追加）：`EMAIL_CODE_DEBUG_PLAINTEXT=1` 且 `APP_ENV=dev` 双条件守卫才写明文，供 check_stage5_e2e / smoke 脚本回读取码；生产恒 NULL。主库已手动 ALTER 同步（011 已登记不可重跑）。
4. **「重注册 409」语义修正**：验证码消费后，已注册邮箱因防枚举拿不到新码，正常重复注册命中 400「验证码错误或已失效」而非 409；409 只在并发注册竞态出现，由测试用「抢先建用户对手」模拟。原 test_flow 的重注册 409 用例改为重放已消费码 → 400。
5. **测试基建**：conftest 加 autouse `_stub_email_code`（固定验证码 042117 + 静默发信 + 旁路 IP 限频）与 `request_email_code` 辅助函数；IP 限频行为在 test_email_register.py 专用用例里恢复真实现验证（全测试共用 testclient IP，不旁路会跨测试互耗额度）。
6. **测试邮箱域名 `@example.org`**：email-validator 拒收保留域名（.local/.test/example.com），example.org 实测可过。
7. 真实 QQ 邮箱发码走查按计划留 Stage 4 回归（本阶段 pytest 12 个新用例 + 全量 69 绿）。
