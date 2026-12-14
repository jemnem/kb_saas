# MVP5 功能设计方案：忘记密码 / 邮箱重置

> 版本：v1.0（2026-12-14）
> 复用 MVP4 全套地基：email_verification 表（purpose 扩展位）、限频三件套、email_sender、前端倒计时交互。
> **零 migration、零新表**。

---

## 1. 目标

已注册用户忘记密码时，凭邮箱验证码自助重置密码，无需管理员介入。

## 2. 关键决策

| 决策 | 定案 | 理由 |
|---|---|---|
| 流程 | 两步式：`POST /auth/password/reset/code` 发码 → `POST /auth/password/reset` 提交新密码 | 与注册同构，复用两步式定案（D4） |
| 防枚举方向 | **已注册才发码；未注册邮箱静默 200 统一文案不发信** | 与注册相反但不矛盾：注册防的是「探测谁能注册」，重置防的是「探测谁已注册」+ 防任意邮箱轰炸。统一文案不泄露注册状态 |
| 重置成功后 | **吊销该用户全部 refresh token（全端下线）→ 重新签发令牌对返回（自动登录）** | 密码变了旧会话必须死（盗用者拿着旧 refresh 也进不来）；重新签发是因为刚验证过邮箱身份，与「注册即登录」语义一致 |
| 每日上限口径 | 按 email 不分 purpose（注册 + 重置共享 5 封/天） | 保守：封顶单邮箱全天真实发信总量，防轰炸 |
| 60s 重发间隔 | 按 (email, purpose) 隔离 | 注册发码 10s 后可发重置码，互不干扰 |
| 错码上限 | 复用 5 次作废（按行隔离，purpose 天然隔离） | 同现有 |

## 3. 接口契约

### 3.1 POST /auth/password/reset/code

```
请求体：{ "email": EmailStr }
200：{ "message": "若该邮箱已注册，重置验证码已发送，请查收" }   ← 统一文案防枚举
429：{ "detail": "发送过于频繁，请稍后再试" }（IP 限频 / 60s 重发 / 每日上限）
```
服务层：IP 限频（复用 email_code_ip_window）→ 查 `get_user_by_email`，不存在**静默返回** → 60s 重发检查（purpose='password_reset'）→ 每日上限（按 email）→ 生成/哈希/落库（purpose='password_reset'）→ 发信（subject「KB SaaS 密码重置验证码」）。

### 3.2 POST /auth/password/reset

```
请求体：{ "email": EmailStr, "code": 6位数字, "new_password": 8-64 }
200：TokenPairOut（结构同登录，前端直接复用令牌路径）
400：{ "detail": "验证码错误或已失效" }
```
服务层：verify（purpose='password_reset'）→ 单事务：consume + UPDATE "user" SET password_hash + revoke_all_refresh_tokens → 签发新令牌对 + refresh cookie。
- 未注册邮箱提交：无活跃码自然命中 400，无需特判；
- 新密码与旧密码相同：允许（不校验，避免泄露旧密码信息）。

## 4. 前端

- Login.vue 增加第三视图 `forgot`（登录视图「忘记密码？」链接进入）；
- 字段：邮箱 / 验证码（倒计时按钮复用）/ 新密码 / 确认新密码；
- `sendCode` 参数化 purpose（'register' | 'password_reset'）；
- 成功 → toast「密码已重置，已自动登录」→ 跳主界面（旧会话已全端下线，新令牌直接可用）；
- api/auth.ts：`sendPasswordResetCode(email)`、`resetPassword({email, code, new_password})`。

## 5. 代码改动面（预估）

| 层 | 文件 | 改动 |
|---|---|---|
| 服务层 | email_code_service.py | verify_register_code 泛化为 `verify_code(email, code, purpose)`；新增 `send_reset_code` / `reset_password`；邮件模板参数化 subject |
| 路由层 | routers/auth.py | 两个新端点 + PasswordResetIn 模型 |
| 仓储层 | 无改动 | revoke_all_refresh_tokens 现成 |
| 前端 | Login.vue / api/auth.ts / stores/auth.ts | 忘记密码视图 + 两个 API + store action |
| 测试 | tests/integration/test_password_reset.py | ~10 用例 |

## 6. 验收标准

1. 已注册邮箱：发码 → QQ 收信 → 重置成功自动登录；旧密码 401、新密码 200；
2. 重置前登录的旧会话刷新即失效（全端下线）；
3. 未注册邮箱发码：统一文案且不发信；
4. 60s 重发 429、错码 5 次作废、过期码 400、重放 400；
5. 前端忘记密码视图走查全链路；
6. pytest 全量绿 + smoke 不回归。

## 7. 任务拆分

| Stage | 内容 | 交付 |
|---|---|---|
| D1 接口层 | service 泛化 + 两端点 + pytest | commit |
| D2 前端 | 忘记密码视图 + API 封装 | commit |
| D3 回归走查 | pytest 全量 + 真实 QQ 邮箱走查 + 文档 | commit + 更新待解决问题.md（该项移出 Backlog） |
