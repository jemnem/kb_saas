-- 007: 引擎原生材料级溯源快照（MVP2 Stage 1）
-- assistant 消息随流落库时附 citations JSONB（本次回答依据的 chunks/实体/关系，
-- 来自 aquery_data 检索结果）。历史消息回放直接读快照，不重查引擎。
-- user 消息恒为 NULL；缓存命中路径无检索数据也为 NULL（前端隐藏来源面板）。
ALTER TABLE conversation_message
    ADD COLUMN IF NOT EXISTS citations JSONB;
