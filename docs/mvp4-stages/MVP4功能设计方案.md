# MVP4 功能设计方案：邮箱验证码注册

> 版本：v1.0（2026-12-14）
> 范围：注册链路改造为「邮箱 + 验证码」，登录方式定案，令牌存储策略定案。
> 本文档是 MVP4 的唯一设计准绳；阶段实现记录沉淀到对应 stage 文档。

---

## 1. 背景与目标

当前注册仅收 `username + password`，无邮箱、无任何身份验证手段，注册门槛为零。MVP4 目标：

1. 注册必须通过**邮箱验证码**完成，保证邮箱真实可用
2. **邮箱成为唯一登录账号**（决策 D1，见下）
3. 登录态存储策略定案并文档化（决策 D2，见下）
4. 发件通道已就绪：SMTP 配置（飞书企业邮箱）+ `email_sender.py` 均已完成并实测通过

---

## 2. 范围

### 2.1 本期做

| 功能 | 说明 |
|---|---|
| 发送验证码接口 | `POST /auth/email/code`，含频控与防枚举 |
| 注册接口改造 | 携带邮箱 + 验证码，成功即登录（返回令牌对） |
| 登录接口改造 | 邮箱 + 密码（替代原用户名 + 密码） |
| users 表重建 | 清空存量用户，email 设 `NOT NULL UNIQUE` |
| email_verification 表 | 验证码哈希、时效、尝试次数、消费状态 |
| IP 限流 | 复用现有 PG 窗口表，新增 `email_code` 类型 |
| 前端注册视图 | 登录页新增注册表单（邮箱/验证码/倒计时/昵称/密码） |
| 原型同步 | 新建 `mvp4-prototype.html` |

### 2.2 明确不做（本期）

| 项 | 归宿 |
|---|---|
| 邮箱验证码登录（免密登录） | Backlog，见 §3.1 |
| 忘记密码 / 邮箱重置 | Backlog（验证码表 `purpose` 字段已预留扩展位） |
| 邮箱修改、换绑 | Backlog |
| 邮箱营销/通知类邮件 | 不做 |

---

## 3. 关键决策（含用户委托定案项）

### 3.1 D1：登录方式 = 邮箱 + 密码（定案）

| 方案 | 结论 |
|---|---|
| 邮箱 + 密码 | ✅ **采用**。SaaS 用户登录频率高，密码登录无邮件延迟、零边际成本；密码体系（argon2 + 时序对齐 + 刷新令牌轮换）已在 Stage 4 建好，只需把登录标识从用户名换成邮箱 |
| 邮箱验证码登录 | ❌ 不进本期。每次登录发一封邮件，登录高峰期成本与延迟不可忽视；其核心价值是「无密码体系」，与已有密码体系并存属于双轨冗余。留 Backlog，若未来做「密码登录 + 验证码登录二选一」再评估 |

**理由摘要**：注册用验证码解决的是「邮箱真实性」，登录用密码解决的是「高频便捷性」——两者职责不同，不冲突。

### 3.2 D2：令牌存储 = 维持现有架构（定案，不用 localStorage）

现状（Stage 7 已实现）即为安全最优，**本期不改，仅文档化**：

| 令牌 | 存储位置 | 理由 |
|---|---|---|
| access token（HS256，30min） | **Pinia store 内存变量**，不落盘 | localStorage / 普通 Cookie 都会被 XSS 一锅端；内存变量随页面刷新消失，属可接受的代价 |
| refresh token（opaque，14d） | **HttpOnly Cookie**（`path=/auth`，SameSite=Lax，prod 加 Secure） | JS 不可读，XSS 偷不走；仅 /auth 路径携带，CSRF 面最小 |
| 页面刷新 / access 过期 | 前端静默调 `/auth/refresh`（读 Cookie 换新令牌对） | 用户无感知；refresh 轮换 + 重放检测已在后端就位 |

**为什么不选 localStorage**：XSS 攻击可读取 localStorage 全部内容。本系统支持用户上传任意文档（内容经 LLM 渲染回显），XSS 面不为零，必须坚持 HttpOnly 方案。

### 3.3 D3：账号模型（沿承本对话已确认决策）

- **邮箱 = 唯一登录账号**，`email` 列 `NOT NULL UNIQUE`
- `username` 保留为**昵称**（仅展示，允许重复，不再参与登录与唯一性）
- **存量用户清空重建**（开发阶段自造数据，可弃）
- 注册即建默认租户（隐式租户模式不变），注册者是 owner

### 3.4 D4：注册流程 = 两步式（沿承）

先 `POST /auth/email/code` 发码，再 `POST /auth/register` 提交完整信息。单步式（注册表单里嵌发码按钮一次提交）被否：无法在提交前校验邮箱可用性，验证码与注册信息耦合。

---

## 4. 数据模型

### 4.1 users 表重建（migration 011）

> 编号说明：migration 001~010 已被 Stage 1~6 与 MVP3 用尽（010_citations 为最新），本期从 **011** 起。

```sql
-- 清空后重建（开发阶段数据可弃；清空脚本见 scripts/reset_accounts.sql）
CREATE TABLE users (
    id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id     UUID NOT NULL REFERENCES tenant(id),
    email         TEXT NOT NULL UNIQUE,
    username      TEXT NOT NULL,          -- 昵称，仅展示
    password_hash TEXT NOT NULL,
    role          TEXT NOT NULL DEFAULT 'owner',
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);
```

**清空范围**（`scripts/reset_accounts.sql`）：`users`、`refresh_token`、`email_verification`、配额/限流窗口行、摘录行（`excerpt` 随 user_id 外键级联）；**tenant 与知识库（kb/文档/LightRAG 存储）保留不动**，旧 tenant 成为无主孤儿数据，无害。

### 4.2 email_verification 表（migration 011）

```sql
CREATE TABLE email_verification (
    id          UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    email       TEXT NOT NULL,
    code_hash   TEXT NOT NULL,           -- 只存哈希，复用 hash_refresh_token 同款 SHA-256
    purpose     TEXT NOT NULL DEFAULT 'register',  -- 预留 'password_reset' 等扩展
    attempts    INT  NOT NULL DEFAULT 0, -- 错码累计，满 5 作废
    expires_at  TIMESTAMPTZ NOT NULL,    -- 10 分钟
    consumed_at TIMESTAMPTZ,             -- 非空 = 已消费（一次性）
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX idx_email_verification_email ON email_verification (email, created_at DESC);
```

- 同一邮箱重复发码：**旧行直接作废**（`consumed_at = now()`），只留最新一码，杜绝多码并存歧义
- 过期行由发码时顺带清理（`DELETE WHERE expires_at < now() - interval '1 day'`），不引入定时任务

### 4.3 限流窗口表扩展

现有 PG 窗口表新增 `type = 'email_code'`，无 schema 变更。

---

## 5. 接口契约

### 5.1 POST /auth/email/code — 发送验证码

```
请求体：{ "email": "<EmailStr, ≤254>" }
200：{ "message": "若该邮箱可用，验证码已发送，请查收" }
429：{ "detail": "发送过于频繁，请稍后再试" }
```

- **统一文案防枚举**：邮箱已注册、触发频控之外的一切失败，都返回同一句 200 文案、不发码
- 触发频控（60s 重发间隔 / 每邮箱每日 5 封 / IP 每分钟超限）返回 429
- 前端收到 200 即启动 60s 倒计时

### 5.2 POST /auth/register — 注册（成功即登录）

```
请求体：{ "email": ..., "code": "<6位数字>", "username": "<昵称 3-32>", "password": "<8-64>" }
201：TokenPairOut { access_token, refresh_token, token_type, user }
400：{ "detail": "验证码错误或已失效" }   （错码满 5 次同文案，不作区分提示）
409：{ "detail": "该邮箱已被注册" }       （唯一约束兜底，正常流程不该走到）
422：Pydantic 格式校验失败
```

- 服务端按 `(email, purpose='register')` 取**最新未消费**验证码行校验：过期 → 400；错码 → `attempts += 1`，满 5 作废并 400；正确 → 标记 `consumed_at` 后事务内建用户 + 租户
- 返回体结构与现有登录完全一致，前端可复用整套令牌处理逻辑

### 5.3 POST /auth/login — 登录（标识换成邮箱）

```
请求体：{ "email": ..., "password": ... }
200：TokenPairOut（不变）
401：{ "detail": "邮箱或密码错误" }   （统一文案 + dummy hash 时序对齐，复用现有逻辑）
```

### 5.4 UserOut 变更

```json
{ "id", "email", "username", "role", "tenant_id", "tenant_name" }
```

`username` 语义变为昵称；前端顶栏展示处不变。

---

## 6. 安全设计

### 6.1 验证码参数表

| 参数 | 值 | 配置项 | 防什么 |
|---|---|---|---|
| 形态 | 6 位数字 | — | — |
| 有效期 | 10 分钟 | `EMAIL_CODE_TTL_MINUTES` | 时效窗口滥用 |
| 存储 | 只存 SHA-256 哈希 | — | 库泄露拿不到明文码 |
| 一次性 | 注册成功即 `consumed_at` | — | 重放 |
| 错码上限 | 同一码 5 次作废 | `EMAIL_CODE_MAX_ATTEMPTS` | 6 位码爆破 |
| 重发间隔 | 同邮箱 60s | `EMAIL_CODE_RESEND_SECONDS` | 骚扰轰炸 |
| 每日上限 | 同邮箱 5 封/天 | `EMAIL_CODE_DAILY_LIMIT` | 刷成本 |
| IP 限频 | 复用 PG 窗口表 | `RATE_LIMIT_EMAIL_CODE_PER_MINUTE`（默认 5） | 脚本批量刷 |
| 枚举防御 | 发码接口统一文案 | — | 探测已注册邮箱 |
| 日志纪律 | 验证码明文与 SMTP 密码永不进日志 | — | 泄露 |

### 6.2 验证码生命周期

```mermaid
stateDiagram-v2
    [*] --> active: 发码（存哈希/10min）<br/>同邮箱旧码作废
    active --> consumed: 注册成功（一次性）
    active --> invalidated: 错码满 5 次 / 重发新码
    active --> expired: 超过 10 分钟
    consumed --> [*]
    invalidated --> [*]
    expired --> [*]
```

### 6.3 注册时序

```mermaid
sequenceDiagram
    participant FE as 前端（登录页·注册视图）
    participant BE as FastAPI /auth
    participant PG as PostgreSQL
    participant SMTP as 飞书 SMTP

    FE->>BE: POST /auth/email/code {email}
    BE->>BE: IP 限频 / 60s 重发 / 每日上限 / 防枚举检查
    BE->>PG: 旧行作废 + 写入 code_hash（10min）
    BE->>SMTP: send_email（验证码 HTML）
    BE-->>FE: 200 统一文案
    FE->>FE: 启动 60s 倒计时
    FE->>BE: POST /auth/register {email, code, 昵称, 密码}
    BE->>PG: 校验（未过期/未消费/attempts<5）→ 哈希比对
    BE->>PG: 事务：标记 consumed + 建用户 + 建租户 + 登记刷新令牌
    BE-->>FE: 201 TokenPairOut（access 进内存，refresh 进 HttpOnly Cookie）
```

---

## 7. 邮件通道（已就绪，无需新开发）

| 项 | 状态 |
|---|---|
| SMTP 配置 | `.env` 已配置（飞书企业邮箱，`smtp.feishu.cn:465`） |
| 发件人 | `no_reply@email.rustybrain.top`（显示名 KB SaaS），登录身份为 `wesley.wei@rustybrain.top` |
| 发信模块 | `src/app/email_sender.py` 已完成并实测通过（真实 + mock 双通道） |
| dev mock | SMTP 配置留空时验证码打印进日志，不发真实邮件 |
| 域名别名收尾 | `email.rustybrain.top` 尚未在飞书侧正式注册为域名别名（SPF 已合格，到达率无虞），登记进待解决问题 Backlog |

**验证码邮件正文**：HTML 简洁模板（验证码大字号展示 + 有效期提示 + 「非本人操作请忽略」），由 `email_sender.py` 发送。

---

## 8. 前端设计

### 8.1 登录页改造

- 现有登录页新增 **「登录 / 注册」视图切换**（沿用现有手写 CSS 风格与设计令牌）
- 注册表单字段：**邮箱** / **验证码**（输入框 + 「获取验证码」按钮，成功后 60s 倒计时置灰）/ **昵称**（3-32）/ **密码**（8-64）
- 错误映射：400 →「验证码错误或已失效」；409 →「该邮箱已被注册」；422 → 字段级提示；429 →「发送过于频繁」
- 前端预校验：邮箱格式、密码长度、验证码 6 位数字，与服务端边界一致

### 8.2 令牌处理（不变，复用现有）

注册 201 与登录 200 的响应走同一条路径：access 进 Pinia 内存、refresh 由后端写 HttpOnly Cookie、401/页面刷新静默 `/auth/refresh`。

### 8.3 api/auth.ts 变更

- `registerEmailCode(email)`、`register({email, code, username, password})` 类型化封装
- `login(email, password)` 参数类型改为邮箱

---

## 9. 原型同步（硬性规则）

**凡改动设计方案，必须同步 HTML 原型**。本期新建 `docs/prototypes/mvp4-prototype.html`：

- 以 mvp1 原型登录页为基线，扩展「注册」视图（视图切换、验证码倒计时交互、错误态展示）
- 原型覆盖：注册表单全字段、倒计时状态、验证码错误态、频控提示态

---

## 10. 任务拆分（D1~D5）

| 阶段 | 内容 | 交付 |
|---|---|---|
| D1 原型同步 | mvp4-prototype.html 登录+注册视图 | 原型可交互，用户过目 |
| D2 数据层 | migration 011（users 重建 + email_verification）、reset_accounts.sql、verification_repo、user_repo 适配 email | 单测：仓储层 |
| D3 接口层 | email/code（频控+防枚举）、register、login 改造、限流新类型、邮件模板 | pytest 全量回归 |
| D4 前端 | 登录页注册视图、api/auth.ts、倒计时、错误映射 | 联调通过 |
| D5 回归走查 | smoke + 真实邮箱注册走查（QQ 邮箱收码） | 全链路验收 |

执行规则沿承：**每阶段完成单独 commit；整体完成后统一 code review + 最终报告，不再分阶段审核**。

---

## 11. 验收标准

1. 全新邮箱走完 发码 → 收信 → 注册 → 自动登录 全链路，QQ 邮箱收码无延迟
2. 已注册邮箱再次发码：返回统一文案且不发信（防枚举）
3. 60s 内重复发码 → 429；错码 5 次后正确码也失效
4. 验证码过期（>10min）→ 400；消费过的码重放 → 400
5. 登录用邮箱（旧用户名登录 → 401）
6. 页面刷新后 access token 静默续期，无感登录态保持
7. pytest 全量通过；smoke 脚本通过
8. `SMTP_*` 留空时验证码进日志（dev mock），不抛异常

---

## 12. 登记进 docs/待解决问题.md

- `email.rustybrain.top` 域名别名在飞书侧的正式注册与成员别名挂载（SPF 已合格，属规范收尾）
- 邮箱验证码登录（Backlog）
- 忘记密码重置（Backlog，`purpose` 字段已预留）
