# MVP4 最终报告：邮箱验证码注册

> 2026-12-14 · 分支 `feature/mvp4-email-register`（基于 main b6d4e2a）
> 设计准绳：《MVP4功能设计方案.md》；阶段记录见 stage-0~4 各文档「执行记录」章节。
> 结论：**八条验收标准全部通过，pytest 69 绿 + smoke 端到端 7 步全过 + QQ 邮箱真实链路走查通过，可合并 main。**

---

## 1. 交付总览

| Commit | 内容 |
|---|---|
| 6fad1d9 | 前置：设计方案 + SMTP 发信通道（email_sender + config 支持） |
| e2e20c2 | stage 文档拆解（stage-0~4，migration 编号修正为 011） |
| eb5cdc5 | Stage 0：mvp4-prototype.html 原型（浏览器走查 6 项全过） |
| （Stage 1） | 数据层：migration 011 + reset_accounts.sql + email_verification_repo + user_repo email 化 |
| （Stage 2） | 接口层：/auth/email/code + 验证码注册 + 登录邮箱化 + 12 个集成测试 |
| 002eab4 | Stage 3：前端注册视图（tab 切换/倒计时/预校验） |
| b0971ec | Stage 4：回归走查（smoke 取码 debug 列方案 + 真实 QQ 邮箱走查 + Backlog 登记） |
| 676e713 | 整体 code review 修复（XFF 信任边界 + 死代码清理） |

改动规模：33 文件，+4165/-84 行；生产代码约 700 行（服务/路由/仓储/迁移/前端），测试约 700 行。

## 2. 功能落地（对照设计方案）

- **发码 `POST /auth/email/code`**：IP 分钟限频 → 防枚举（已注册不发码仍 200 统一文案，且消耗 IP 额度）→ 每邮箱每日 5 封 → 60s 重发间隔 → 6 位 secrets 码（%06d 保前导零）→ SHA-256 哈希落库（同邮箱旧码作废）→ SMTP 发信（asyncio.to_thread 防阻塞）。
- **注册 `POST /auth/register`**：6 位 code pattern 校验 → 活跃码哈希比对（secrets.compare_digest）→ 错码 attempts+1 满 5 作废 → **消费码 + 建租户 + 建用户同一事务**（唯一约束冲突回滚不烧码）→ 201 即登录（TokenPairOut + HttpOnly refresh Cookie，与登录同一条令牌路径）。
- **登录 `POST /auth/login`**：标识从 username 切换为 email（EmailStr 校验、落库统一小写），统一 401 文案 + dummy hash 时序对齐保留；`get_user_by_username` 已删除不留兼容。
- **数据层**：`"user"` 表 email NOT NULL UNIQUE、username 降级昵称去唯一约束；`email_verification` 表（哈希/purpose 扩展位/attempts/consumed_at/debug_plaintext）；`email_code_ip_window` IP 限频表。
- **前端**：登录页 登录/注册 tab 切换；注册表单（邮箱/验证码+60s 倒计时按钮/昵称/密码）；前端预校验与后端边界一致；错误文案透传后端（400/409/422/429 全覆盖）；令牌处理零改动（access 内存 + refresh HttpOnly Cookie）。

## 3. 验收结果（设计方案 §11 八条）

| # | 标准 | 结果 |
|---|---|---|
| 1 | 全新邮箱 发码→收信→注册→自动登录 | ✅ QQ 邮箱真实收信（UID 2953）→ 注册 201；浏览器走查注册自动登录跳主界面 |
| 2 | 已注册邮箱再发码：统一文案且不发信 | ✅ 复查收件箱无新邮件；测试覆盖 |
| 3 | 60s 重发 429；错码 5 次正确码也失效 | ✅ curl 实测 + 测试覆盖 |
| 4 | 过期码 400；消费过的码重放 400 | ✅ 直改库加速测试 + curl 重放实测 |
| 5 | 登录用邮箱，旧用户名失败 | ✅ 旧用户名串当邮箱 → 422（EmailStr）；错密码 401 统一文案 |
| 6 | 页面刷新静默续期 | ✅ reload 后 /auth/refresh 200 + /auth/me 200，无感恢复 |
| 7 | pytest 全量 + smoke | ✅ 69 绿（较 main 净增 24）；smoke 端到端 7 步全过 |
| 8 | SMTP 留空走 dev mock | ✅ 测试全程 mock 通道绿；mock 分支零改动 |

既有功能零回归：smoke 闭环（建库→上传→SSE 提问→删档→删库）+ 集成套件（excerpts/sessions/doc_meta/citations/graph）全绿——users 清空重建未破坏 tenant/KB 关联查询。

## 4. 整体 code review 结论

**发现并当场修复（commit 676e713）**：
1. `_client_ip` 无条件信任 `X-Forwarded-For`——直连场景可伪造头轮换 IP 绕过发码限频。修复：仅 prod（可信反代后）信任 XFF 首跳。
2. `auth.py` 残留无引用的 `_USERNAME_PATTERN`/`import re`，清理。

**review 通过项（要点抽查）**：
- 事务边界：消费验证码与建用户同事务同连接（`*_conn` 变体），冲突回滚不烧码（有专项测试断言 consumed_at 回 NULL）；
- 时序安全：compare_digest、登录 dummy hash 对齐保留；
- 防枚举一致性：频控先于防枚举判断（已注册邮箱也消耗 IP 额度）、发码/登录文案统一；
- 依赖：email-validator 入 requirements + lock；
- 调试通道：debug_plaintext 列 EMAIL_CODE_DEBUG_PLAINTEXT=1 且 APP_ENV=dev 双守卫，生产恒 NULL。

**功能 review**：与 Stage 4 验收合并执行（见 §3），无新增功能缺口。

## 5. 与设计方案的偏差（均已沉淀进 stage 文档执行记录）

| 偏差 | 原因 |
|---|---|
| users 重建从 DROP+CREATE 改为「清空 + ALTER」 | 五张业务表外键指向 "user"，DROP CASCADE 会连带炸表 |
| 新增 `doc_meta` 清空 | `updated_by NOT NULL` 引用 user，原方案遗漏 |
| IP 限频新建 `email_code_ip_window` 而非复用 rate_limit_window | 现表主键含 tenant_id NOT NULL 外键，发码发生在认证前无租户 |
| 回退文件放 `migrations/down/` 子目录 | migrate.py/conftest 非递归 glob 平级 .sql，放平级会被误跑 |
| 验证码消费后重复注册命 400 而非 409 | 防枚举使已注册邮箱拿不到新码；409 仅并发竞态（有对手模拟测试） |
| auth.py 最小适配随 Stage 1 提交 | 仓储签名变更需保持每阶段测试全绿 |

## 6. 走查发现的运维待办

- **邮件 From 显示为登录身份**（wesley.wei@rustybrain.top）而非 no_reply 别名：`.env` 配置正确，原因是 `email.rustybrain.top` 域名别名未在飞书侧正式注册被改写——登记 Backlog，不阻塞本期。
- `docs/待解决问题.md` 已追加 §B 三条 Backlog：域名别名正式注册、验证码登录（purpose 扩展位已预留）、忘记密码（同上）。

## 7. 遗留与建议

- 生产部署前：确认反代配置覆盖 XFF（现 `_client_ip` 逻辑已按 prod 信任首跳）；确认 `EMAIL_CODE_DEBUG_PLAINTEXT` 在生产环境变量中不存在。
- 合并建议：squash 保留各 stage commit 直接 merge（提交历史即阶段记录），合并后删除分支。
- 后续迭代入口：`purpose` 字段已为验证码登录/忘记密码留好扩展位；验证码过期行由发码顺带清理（1 天前），无需定时任务。
