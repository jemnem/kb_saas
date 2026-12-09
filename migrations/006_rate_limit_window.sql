-- 006: 限流窗口表——限流器从进程内存迁到 PG（跨实例共享，自动扩容安全）。
-- 固定分钟窗口：(tenant, kind, window_start) 一行一个窗口，UPSERT 自增。
-- 窗口翻转（count=1）时顺带清理该租户的过期行，免定时任务。
CREATE TABLE rate_limit_window (
    tenant_id    UUID NOT NULL REFERENCES tenant(id) ON DELETE CASCADE,
    kind         TEXT NOT NULL,
    window_start TIMESTAMPTZ NOT NULL,
    count        INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (tenant_id, kind, window_start)
);
CREATE INDEX idx_rate_limit_window_start ON rate_limit_window (window_start);
