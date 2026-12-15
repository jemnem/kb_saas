-- 013 回退：删除查询异步 job 表（MVP6 Stage 6）。
--
-- 注意：本文件位于 migrations/down/ 子目录，migrate.py 与测试 conftest 都按
-- 非递归 glob("*.sql") 执行 migrations/ 平级文件，不会误跑回退脚本。
-- 手动回退主库后必须同步删登记行，否则 013 永远"已应用"：
--     DELETE FROM schema_migrations WHERE id = 13;

DROP INDEX IF EXISTS idx_query_job_status;
DROP INDEX IF EXISTS idx_query_job_user;
DROP TABLE IF EXISTS query_job;
