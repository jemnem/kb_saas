-- 005: 配额计数增加 user 维度（成员级审计）
-- 主键从 (tenant, day, kind) 扩为 (tenant, day, kind, user)：
-- 租户配额判定按 SUM 聚合，同时留下"谁消耗的"审计线索。
ALTER TABLE usage_counter DROP CONSTRAINT usage_counter_pkey;
ALTER TABLE usage_counter ADD COLUMN user_id UUID NOT NULL REFERENCES "user"(id);
ALTER TABLE usage_counter ADD PRIMARY KEY (tenant_id, day, kind, user_id);
