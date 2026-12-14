-- 011 回退：恢复 username 唯一约束的旧 "user" 结构，删除 MVP4 新增两表。
--
-- 注意：本文件位于 migrations/down/ 子目录，migrate.py 与测试 conftest 都按
-- 非递归 glob("*.sql") 执行 migrations/ 平级文件，不会误跑回退脚本。
-- 手动回退主库后必须同步删登记行，否则 011 永远"已应用"：
--     DELETE FROM schema_migrations WHERE id = 11;

ALTER TABLE "user" DROP CONSTRAINT user_email_key;
ALTER TABLE "user" DROP COLUMN email;
ALTER TABLE "user" ADD CONSTRAINT user_username_key UNIQUE (username);

DROP TABLE IF EXISTS email_code_ip_window;
DROP TABLE IF EXISTS email_verification;
