-- 003: 会话消息表（Stage 5 查询会话历史）
-- 一张表存问答两方：role 区分 user/assistant，session_id 标识一轮多轮对话。
-- 归属列 tenant_id/kb_id 沿用业务铁律：查询一律带租户过滤。
CREATE TABLE IF NOT EXISTS conversation_message (
    id          UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id   UUID NOT NULL REFERENCES tenant(id),
    kb_id       UUID NOT NULL REFERENCES kb(id) ON DELETE CASCADE,
    session_id  TEXT NOT NULL,
    role        TEXT NOT NULL CHECK (role IN ('user', 'assistant')),
    content     TEXT NOT NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_conv_session
    ON conversation_message (tenant_id, kb_id, session_id, created_at);
