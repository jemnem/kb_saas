-- 013: 查询异步 job（MVP6 Stage 6）——202 + job_id 提交，后台生成完整回复落库，GET 轮询。
--
-- 生成与推送解耦（待解决问题 §2.1）：job 行是后台生成的载体；answer/citations
-- 不复制进本表，completed 后经 assistant_message_id 从 conversation_message 读
-- （单一事实来源，与 Web 会话历史天然一致）。
-- 故意不加外键（conversation_id/kb_id 均为弱引用）：会话中途被删除时 job 仍能
-- 走到 failed 终态（有 FK 会在 mark_completed 时炸出无法收尾的中间态）；
-- 孤儿 job 行随重启扫尾与终态推进自然收敛，查询按归属过滤。

CREATE TABLE query_job (
    id                uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id         uuid        NOT NULL,
    user_id           uuid        NOT NULL,
    kb_id             uuid        NOT NULL,
    conversation_id   uuid        NOT NULL,   -- 会话行（沿用 ensure_session 产物）
    assistant_message_id uuid,                -- completed 后回填，轮询取结果的数据源
    status            text        NOT NULL DEFAULT 'pending'
                      CHECK (status IN ('pending', 'running', 'completed', 'failed')),
    error             text,
    created_at        timestamptz NOT NULL DEFAULT now(),
    started_at        timestamptz,
    finished_at       timestamptz
);

CREATE INDEX idx_query_job_user ON query_job(user_id, created_at DESC);
CREATE INDEX idx_query_job_status ON query_job(status) WHERE status IN ('pending', 'running');
