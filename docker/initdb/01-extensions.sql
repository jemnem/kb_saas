-- 容器首次初始化（pgdata 卷为空时）自动执行。
-- 之后重建容器不会重复执行；换新数据卷时才会再跑。
CREATE EXTENSION IF NOT EXISTS vector;
