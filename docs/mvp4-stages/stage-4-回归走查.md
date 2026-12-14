# Stage 4 — 回归与走查

> 拆自《MVP4功能设计方案.md》§11。

### 阶段目标
全链路验收 + 既有功能零回归确认。

### 🔧 具体任务
1. **pytest 全量**：`tests/unit + tests/integration` 全绿，数量只增不减；
2. **smoke**：`scripts/smoke.sh` 通过（smoke 内注册步骤需适配邮箱验证码——SMTP 留空走 mock：mock 通道验证码进日志，smoke 改为直查 email_verification 行无法拿明文（哈希）——**方案：smoke 环境提供 `EMAIL_CODE_DEBUG_PLAINTEXT=1` 时把明文码冗余写进 email_verification 一列仅供测试**，或更简单：smoke 用 monkeypatch 不可行（真进程），采用 debug 列方案并在 011 migration 注释标明「仅测试用，生产禁用」；二选一在实施时定，倾向 debug 列）；
3. **真实走查**（浏览器 + QQ 邮箱）：
   - 全新邮箱注册全链路：发码 → QQ 收信（发件人 no_reply@email.rustybrain.top）→ 注册 → 自动登录 → 刷新页面登录态保持；
   - 防枚举：已注册邮箱发码 → 统一文案且收不到信；
   - 60s 重发 429、错码 5 次、过期码（改库加速）、重放已消费码；
   - 登录：邮箱+密码 happy / 401；
4. **既有功能抽查**：登录后知识库上传、问答 SSE、摘录收藏、文档编辑——确认 users 重建未破坏关联查询（tenant 保留策略生效）；
5. **清尾**：`docs/待解决问题.md` 追加 Backlog 三条（域名别名正式注册、验证码登录、忘记密码）。

### ✅ 验收标准（对齐设计方案 §11）
八条验收标准逐条打勾，结果记录在本文件「实现记录」章节。

### 常见坑
- 走查账号数据与 smoke 残留互相挡重名——smoke 开头清残留的老规矩延续；
- mock 通道（SMTP 留空）下 send_email 走日志，走查真实收信必须用真实 SMTP 配置。

---

## 实现记录（2026-12-14）

### 验收标准逐条核对（对齐设计方案 §11）

| # | 标准 | 结果 | 证据 |
|---|---|---|---|
| 1 | 全新邮箱发码→收信→注册→自动登录全链路 | ✅ | QQ 邮箱（wesleywei0756@qq.com）真实收信（UID 2953，验证码 505603），curl 注册 201 令牌对；浏览器走查 walk1@example.org 注册成功跳主界面 |
| 2 | 已注册邮箱再发码：统一文案且不发信 | ✅ | 200 统一文案；复查 QQ 收件箱无新邮件（UID 仍 2953）；pytest test_send_code_enumeration_defense |
| 3 | 60s 重发 429；错码 5 次正确码也失效 | ✅ | curl 实测 429「发送过于频繁」；pytest test_send_code_resend_interval / test_register_wrong_code_five_times_burns_code |
| 4 | 过期码 400；消费过的码重放 400 | ✅ | pytest（直改库加速）；curl 重放 505603 → 400 |
| 5 | 登录用邮箱；旧用户名登录失败 | ✅ | 浏览器 walk1 登录成功/错密码 401「邮箱或密码错误」；旧用户名串当邮箱 → 422（EmailStr 拦截） |
| 6 | 页面刷新 access 静默续期 | ✅ | 浏览器 reload 后仍登录，网络面板见 POST /auth/refresh 200 + GET /auth/me 200 |
| 7 | pytest 全量通过；smoke 通过 | ✅ | pytest 69 绿（Stage 1 前 45 + 新增 24）；smoke 端到端 7 步全过（含 SSE 提问） |
| 8 | SMTP 留空时验证码进日志不抛异常 | ✅ | pytest 全程 mock 通道绿；email_sender mock 分支未改动 |

### 既有功能零回归抽查

- smoke 闭环覆盖：建库 → 上传 PDF → 轮询 processed → SSE 流式提问命中 → 删文档 → 再问确认失效 → 删库，全部通过——users 清空重建未破坏 tenant/KB 关联查询；
- pytest 集成套件（excerpts/sessions/doc_meta/citations/graph/query）全绿。

### 走查发现的待办（已登记 docs/待解决问题.md §B）

- **邮件 From 被飞书改写**：`.env` 已配 `SMTP_SENDER=no_reply@email.rustybrain.top`，但真实邮件 From 显示登录身份 `wesley.wei@rustybrain.top`——原因是域名别名未在飞书侧正式注册，别名注册后自然生效，登记 Backlog 不阻塞本期。
- **smoke 取码方案落地**：`EMAIL_CODE_DEBUG_PLAINTEXT=1` + `APP_ENV=dev` 双守卫写 `email_verification.debug_plaintext` 列，check_stage5_e2e 异步直读库取码（本阶段顺手修了同步壳里 asyncio.run 嵌套的报错）。

### 走查方式备注

- 真实走查后端跑在本机 8000（EMAIL_CODE_DEBUG_PLAINTEXT=1），前端 vite 5173；
- QQ 邮箱收信经 qq-email skill（IMAP）自动取码，无需人工转述。
