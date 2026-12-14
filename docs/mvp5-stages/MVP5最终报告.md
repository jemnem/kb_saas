# MVP5 最终报告：忘记密码 / 邮箱重置

> 2026-12-14 · 分支 `feature/mvp4-email-register`（MVP4 之上继续）
> 设计准绳：《MVP5功能设计方案-忘记密码.md》。
> 结论：**六条验收标准全部通过，pytest 82 绿（净增 13）+ 浏览器走查 5 项全过 + QQ 邮箱真实链路走查通过，零 migration 零新表。**

---

## 1. 交付总览

| Commit | 内容 |
|---|---|
| （含设计方案） | MVP5功能设计方案-忘记密码.md（两步式/防枚举方向/全端下线/限频口径定案） |
| （D1） | 接口层：email_code_service 泛化 purpose + 两端点 + 13 个集成测试 |
| aac06b5 | D2：前端忘记密码第三视图 + API 封装 |
| （D3） | 回归走查 + Backlog 更新 + 本报告 |

改动规模：5 文件 +511/-25（D1）、3 文件 +139/-23（D2）——零 migration、零新表，`purpose='password_reset'` 扩展位按 MVP4 预留启用。

## 2. 功能落地（对照设计方案）

- **发码 `POST /auth/password/reset/code`**：复用泛化后的 `_send_code` 通用流程——IP 分钟限频（复用 `email_code_ip_window`）→ **防枚举方向与注册相反**（只给已注册邮箱发码，未注册静默返回统一文案不发信不插行）→ 每日上限**按 email 不分 purpose**（注册+重置共享 5 封/天）→ 60s 重发**按 (email, purpose) 隔离** → 哈希落库（purpose='password_reset'）→ 专用邮件模板「KB SaaS 密码重置验证码」。
- **重置 `POST /auth/password/reset`**：verify_code（purpose 定位）→ **消费码 + UPDATE password_hash + 吊销全部刷新令牌同一事务**（任一步失败整体回滚：码不烧、密码不变、会话还在）→ 返回新令牌对 + HttpOnly refresh Cookie（自动登录）。未注册邮箱无活跃码自然命中 400 无需特判；新旧密码相同允许（不校验避免泄露旧密码信息）。
- **服务层泛化**：`send_register_code`/`send_reset_code` 共享 `_send_code`（防枚举分支按 purpose 分流）；`verify_register_code` → `verify_code(email, code, purpose)`；邮件模板 title/intro 参数化。
- **仓储层**：`update_password_conn` / `revoke_all_refresh_tokens_conn` 事务内变体（安全优先：吊销与改密码同事务）。
- **前端**：登录页第三视图 `forgot`（登录视图「忘记密码？」链接进入）——邮箱 / 验证码（60s 倒计时按钮复用）/ 新密码 / 确认新密码；`sendCode` 按 purpose 分流；字段级预校验与后端一致（6 位码、8-64 密码、两次一致）；成功 toast「原会话已在全部设备下线」→ 跳主界面。
- **API/store**：`authApi.sendPasswordResetCode` / `authApi.resetPassword`（TokenPairOut 与 login 同构）；`auth.resetPassword` action 复用 `_adopt` 令牌路径。

## 3. 验收结果（设计方案 §6 六条）

| # | 标准 | 结果 |
|---|---|---|
| 1 | 已注册邮箱：发码→QQ收信→重置成功自动登录；旧密码 401、新密码 200 | ✅ 真实链路：QQ 收信 UID 2956（主题「KB SaaS 密码重置验证码」、码 580790）→ 重置 200 令牌对 → 旧密码 401 / 新密码 200 |
| 2 | 重置前旧会话刷新即失效（全端下线） | ✅ 重置前登录所得旧 refresh token 重放 → 401；库内 revoked_at 已置位 |
| 3 | 未注册邮箱发码：统一文案且不发信 | ✅ curl 实测统一文案；测试断言零发信零插行 |
| 4 | 60s 重发 429、错码 5 次作废、过期码 400、重放 400 | ✅ 测试覆盖（13 用例）+ curl 码重放实测 400 |
| 5 | 前端忘记密码视图走查全链路 | ✅ 浏览器走查 5 项全过：视图渲染/字段校验/倒计时/返回登录 |
| 6 | pytest 全量绿 + smoke 不回归 | ✅ 82 绿（MVP4 69 + 新增 13）；认证改动不触引擎链路 |

**purpose 隔离专项**：注册码不能当重置码用、反之亦然（verify_code 按 purpose 定位活跃码，测试锁定）。

## 4. 真实链路走查记录（D3）

1. `POST /auth/password/reset/code`（wesleywei0756@qq.com）→ 200 统一文案；后端日志确认真实 SMTP 发信（elapsed 1.8s）；QQ 邮箱收信 UID 2956，发件人 `"KB SaaS" <no_reply@email.rustybrain.top>`（MVP4 §B1 域名别名修复后身份正确）；
2. 重置为临时密码 → 旧密码 401 / 新密码 200 / 旧 refresh 重放 401 / 已消费码重放 400；
3. **凭据恢复**：二次走全链路把密码重置回原值 `passw0rd123`（顺带验证 60s 重发间隔真实生效），恢复后登录 200——QQ 账号凭据与走查前一致。

## 5. 测试清单（tests/integration/test_password_reset.py，13 用例）

发码 5：happy（purpose/哈希/主题断言）、未注册静默、60s 重发 429、重发间隔与注册 purpose 隔离、每日上限与注册共享；重置 8：happy+自动登录+旧密码 401+旧 refresh 401、全会话吊销库断言、错码 5 次作废、过期码、消费重放、未注册 400、purpose 隔离、422 边界（密码 7/65 位、code 非 6 位）。

## 6. 遗留与建议

- 合并建议同 MVP4：`feature/mvp4-email-register` 分支整体 squash/merge 进 main（MVP4+MVP5 同分支，历史即阶段记录）。
- Backlog 同步：`docs/待解决问题.md` §B.3「忘记密码」已标记解决；§B.2 验证码登录仍留 Backlog（purpose='email_login' 扩展位依旧可用，本次泛化后接入成本进一步降低）。
- 生产部署检查项沿用 MVP4：`EMAIL_CODE_DEBUG_PLAINTEXT` 生产不存在、反代 XFF 配置。
