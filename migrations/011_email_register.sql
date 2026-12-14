-- 011: 邮箱唯一账号（MVP4）——email 成为唯一登录账号，username 降级为昵称。
--
-- 与设计方案（DROP 后 CREATE）的差异说明：conversation_session / excerpt /
-- usage_counter / refresh_token 都有指向 "user" 的外键，DROP ... CASCADE 会把
-- 这些业务表一起炸掉。这里改用「清空数据 + ALTER 改结构」：清空所有依赖行后
-- 换约束，终态与重建完全一致（email NOT NULL UNIQUE，username 去唯一约束）。
-- 开发阶段自造数据可弃；tenant / kb / LightRAG 存储保留不动，旧租户成孤儿数据。

-- ---------- 清空存量账号与全部依赖行（顺序按外键依赖） ----------
DELETE FROM refresh_token;
DELETE FROM excerpt;
DELETE FROM conversation_message;   -- 随会话删，先删消息避免干扰
DELETE FROM conversation_session;
DELETE FROM usage_counter;
-- doc_meta.updated_by NOT NULL 引用 user：清行后显示名回落引擎原文件名，
-- 文档本体（LightRAG 存储）不受影响
DELETE FROM doc_meta;
DELETE FROM "user";

-- ---------- users 表（实际表名 "user"）结构改造 ----------
-- 昵称可重复：唯一约束移除，登录与唯一性职责全部交给 email
ALTER TABLE "user" DROP CONSTRAINT user_username_key;
ALTER TABLE "user" ADD COLUMN email TEXT;
ALTER TABLE "user" ALTER COLUMN email SET NOT NULL;
ALTER TABLE "user" ADD CONSTRAINT user_email_key UNIQUE (email);
COMMENT ON COLUMN "user".email IS '唯一登录账号，落库前统一小写';
COMMENT ON COLUMN "user".username IS '昵称，仅展示，可重复，不参与登录';

-- ---------- 验证码表（设计方案 §4.2） ----------
CREATE TABLE email_verification (
    id          UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    email       TEXT NOT NULL,
    -- 只存 SHA-256 哈希（与 refresh_token 同款 hash_refresh_token），明文码永不落库
    code_hash   TEXT NOT NULL,
    -- 预留扩展位：register / password_reset / email_login ...
    purpose     TEXT NOT NULL DEFAULT 'register',
    -- 错码累计，满 EMAIL_CODE_MAX_ATTEMPTS 作废（作废 = consumed_at 置位）
    attempts    INT  NOT NULL DEFAULT 0,
    expires_at  TIMESTAMPTZ NOT NULL,
    -- 非空 = 已消费/已作废（一次性）
    consumed_at TIMESTAMPTZ,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    -- 仅 dev 调试：EMAIL_CODE_DEBUG_PLAINTEXT=1 且 APP_ENV=dev 时写入明文，
    -- 供 smoke/e2e 脚本回读取码；生产恒为 NULL（服务层双重条件守卫）
    debug_plaintext TEXT
);
CREATE INDEX idx_email_verification_email
    ON email_verification (email, created_at DESC);

-- ---------- 发码 IP 限频窗口表 ----------
-- 设计方案原文是"复用 rate_limit_window"，但该表主键含 tenant_id NOT NULL 外键，
-- 发码发生在认证前无租户可挂。新增按 IP 的同构窗口表（固定分钟窗口，语义一致）。
CREATE TABLE email_code_ip_window (
    ip           TEXT NOT NULL,
    window_start TIMESTAMPTZ NOT NULL,
    count        INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (ip, window_start)
);
CREATE INDEX idx_email_code_ip_window_start ON email_code_ip_window (window_start);
