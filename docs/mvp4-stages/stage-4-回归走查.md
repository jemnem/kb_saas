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
