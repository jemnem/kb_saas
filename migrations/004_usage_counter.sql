-- 004: 租户用量计数表（Stage 5 配额）
-- 按租户/自然日/类别累计。UPSERT 自增，跨重启持久——无 Redis 的 MVP 用 PG 承担。
CREATE TABLE IF NOT EXISTS usage_counter (
    tenant_id UUID NOT NULL REFERENCES tenant(id) ON DELETE CASCADE,
    day       DATE NOT NULL,
    kind      TEXT NOT NULL CHECK (kind IN ('query', 'upload')),
    count     INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (tenant_id, day, kind)
);
