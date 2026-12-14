# Stage 1 — 数据层：migration 011 + 清空脚本 + 仓储层

> 拆自《MVP4功能设计方案.md》§4。决策依据：D3（邮箱唯一登录账号、存量用户清空重建、username 降级昵称）。

### 阶段目标
users 表重建为邮箱唯一账号模型；新增 email_verification 验证码表；仓储层适配 email 登录与验证码读写。本阶段不写任何接口。

### 前置知识
- migration 编号已用到 **010_citations**（MVP3 溯源），本期从 **011** 起；
- 清空存量用户后 tenant 与知识库**保留不动**（旧 tenant 成孤儿数据，无害）；
- `email_sender.py`、`config.py` SMTP 配置已在「前置」commit（6fad1d9）就绪。

### 🔧 具体任务
1. **migrations/011_email_register.sql**：
   - `users` 表重建：DROP 后 CREATE（`email TEXT NOT NULL UNIQUE`、`username` 注释改昵称语义、其余列不变）；
   - `email_verification` 表：见设计方案 §4.2（code_hash 只存哈希、purpose 默认 'register'、attempts、expires_at、consumed_at、`(email, created_at DESC)` 索引）；
   - 注意 `refresh_token` 对 user 的外键依赖：DROP users 前先 DROP refresh_token（或 CASCADE），重建后恢复约束；
   - 回退文件 `011_email_register.down.sql`（恢复旧 users 结构 + DROP email_verification），**并在主库 schema_migrations 删除登记行**——007 编号被残留登记挡住的教训必须避免；
2. **scripts/reset_accounts.sql**：清空 `users`、`refresh_token`、`email_verification`、配额窗口行、限流窗口行；`excerpt` 随 user 外键级联自动清；执行顺序按外键依赖排序；文件头注释写明「开发环境专用，生产禁用」；
3. **repos/user_repo.py 改造**：
   - `get_user_by_email(pool, email)` 新增（登录用）；
   - `create_user_with_tenant(pool, email, username, password_hash, tenant_name)`：签名加 email；
   - 原 `get_user_by_username` 删除（不留兼容——硬规则，登录标识已切换）；
4. **repos/email_verification_repo.py 新建**：
   - `insert_code(pool, email, code_hash, purpose, ttl_minutes)`：同邮箱旧行先作废（consumed_at=now()）再插入；顺带清理过期行（expires_at < now() - 1 day）；
   - `get_active_code(pool, email, purpose)`：取最新未消费未过期行，返回 dict（id/code_hash/attempts/expires_at）；
   - `bump_attempts(pool, row_id)` → 返回新 attempts（满 5 时调用方作废）；
   - `consume_code(pool, row_id)`：标记 consumed_at=now()；
   - `invalidate_code(pool, row_id)`；
   - `count_sent_today(pool, email)`：当日（本地时区按 UTC 计）发送行数，用于每日 5 封上限；
   - 一律 tenant 无关（验证码发生在认证前），email 过滤即可；
5. **config.py**：新增 `EMAIL_CODE_TTL_MINUTES=10`、`EMAIL_CODE_MAX_ATTEMPTS=5`、`EMAIL_CODE_RESEND_SECONDS=60`、`EMAIL_CODE_DAILY_LIMIT=5`、`RATE_LIMIT_EMAIL_CODE_PER_MINUTE=5`（全部带默认值，field 形式）；`.env.example` 同步。

### 边界场景
| 场景 | 处理 |
|---|---|
| 同邮箱 60s 内重复 insert | 仓储不拦（拦截在接口层限频），但旧行作废逻辑保证只最新一码有效 |
| migration 重跑 | migrate.py 按 id 判重，幂等 |
| reset 脚本重复执行 | TRUNCATE/DELETE 幂等 |

### 需要实现的文件
`migrations/011_email_register.sql`、`migrations/011_email_register.down.sql`、`scripts/reset_accounts.sql`、`src/app/repos/user_repo.py`、`src/app/repos/email_verification_repo.py`、`src/app/config.py`、`.env.example`。

### ✅ 验证方式
对主库执行 migration + reset 脚本成功；仓储层单测：插码/作废旧码/取活跃码/累计尝试/消费/当日计数各行为正确；`pytest tests/unit` 全绿。

### 常见坑
- **回退 migration 后必须同步删主库 schema_migrations 登记行**（007 残留登记挡 007_excerpt 的教训）；
- users 重建后其余模块（query、doc、excerpt、conversation 各 repo）凡 SELECT users 的 SQL 都引用了列清单——重建列不变则无需改，但**必须跑一遍全量 import 冒烟**确认无残留 username-only 查询；
- asyncpg 返回 TIMESTAMPTZ 是 aware datetime，与 `datetime.now(UTC)` 比较时区必须一致。
