-- 007: 摘录表（MVP2 片段收藏）——个人资产（user_id 归属，查询一律带 user_id 过滤），
-- 与原会话解耦是有意设计：source_session_id/source_msg_refs 仅做展示性溯源，
-- 不做外键级联，删除来源会话不影响摘录。
CREATE TABLE excerpt (
    id                 UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id          UUID NOT NULL REFERENCES tenant(id),
    user_id            UUID NOT NULL REFERENCES "user"(id),
    kb_id              UUID NOT NULL REFERENCES kb(id) ON DELETE CASCADE,
    title              VARCHAR(120) NOT NULL,
    content            TEXT NOT NULL,
    source_session_id  VARCHAR(64),
    source_msg_refs    JSONB NOT NULL DEFAULT '[]',
    created_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at         TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX idx_excerpt_user ON excerpt (tenant_id, user_id, kb_id, updated_at DESC);
