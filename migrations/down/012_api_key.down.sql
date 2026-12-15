-- 012 回退：删除 PAT 表（MVP6 Stage 3）。
--
-- 注意：本文件位于 migrations/down/ 子目录，migrate.py 与测试 conftest 都按
-- 非递归 glob("*.sql") 执行 migrations/ 平级文件，不会误跑回退脚本。
-- 手动回退主库后必须同步删登记行，否则 012 永远"已应用"：
--     DELETE FROM schema_migrations WHERE id = 12;

DROP INDEX IF EXISTS idx_api_key_active;
DROP INDEX IF EXISTS idx_api_key_user;
DROP TABLE IF EXISTS api_key;
