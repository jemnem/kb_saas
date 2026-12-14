-- reset_accounts.sql —— 开发环境账号重置：清空全部用户及依赖行。
--
-- ⚠️ 开发环境专用，生产禁用。tenant / kb / 文档 / LightRAG 存储保留不动，
-- 清空后旧租户成为无主孤儿数据（无害，可整体重建环境时再处理）。
-- 幂等：重复执行无副作用。按外键依赖排序删除。

DELETE FROM refresh_token;
DELETE FROM excerpt;                 -- user_id 外键（无级联），显式先删
DELETE FROM conversation_message;    -- 随会话级联，先删防干扰
DELETE FROM conversation_session;
DELETE FROM usage_counter;           -- 成员级配额审计行
DELETE FROM doc_meta;                -- updated_by 引用 user，清行后显示名回落引擎文件名
DELETE FROM rate_limit_window;       -- 租户级限流窗口行
DELETE FROM email_verification;      -- MVP4 验证码行
DELETE FROM email_code_ip_window;    -- MVP4 发码 IP 窗口行
DELETE FROM "user";
