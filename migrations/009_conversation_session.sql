-- 009: 会话实体化（MVP3 功能一）——会话成为真实存储行，归属创建它的用户。
-- 决策 D4：完整会话表 + 按用户隔离 + 历史对话不保留（消息表重建直接关联会话）。
-- session_id 语义变化：旧表 TEXT 任意串 → 新体系即 conversation_session.id（UUID）。
-- 标题三态：初始「新会话」→ 首条提问自动取前 30 字（title_custom=false）
-- → 用户改名（title_custom=true，此后不再自动覆盖）。
CREATE TABLE IF NOT EXISTS conversation_session (
    id           UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id    UUID NOT NULL REFERENCES tenant(id),
    user_id      UUID NOT NULL REFERENCES "user"(id),
    kb_id        UUID NOT NULL REFERENCES kb(id) ON DELETE CASCADE,
    title        VARCHAR(50) NOT NULL DEFAULT '新会话',
    title_custom BOOLEAN NOT NULL DEFAULT FALSE,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_conv_session_owner
    ON conversation_session (tenant_id, user_id, kb_id, updated_at DESC);

-- 历史对话不保留（D4）：消息表重建为直接关联会话，删会话消息级联清除
DROP TABLE IF EXISTS conversation_message;
CREATE TABLE conversation_message (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    conversation_id UUID NOT NULL REFERENCES conversation_session(id) ON DELETE CASCADE,
    role            TEXT NOT NULL CHECK (role IN ('user', 'assistant')),
    content         TEXT NOT NULL,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_conv_message
    ON conversation_message (conversation_id, created_at);
