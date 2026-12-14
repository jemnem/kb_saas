-- 010: 回答溯源材料快照（MVP3 功能三）。
-- citations JSONB 只由 AI 回复携带（user 消息恒 NULL）；结构与 SSE citations
-- 事件完全一致：{chunks:[{chunk_id,file_path,snippet}], entities:[...], relationships:[...]}。
-- 快照与回答正文同一次 save_message 落库（避免"正文有了、依据没有"）；
-- 直答 bypass / query 缓存命中无检索材料 → NULL（前端无溯源入口）。
ALTER TABLE conversation_message ADD COLUMN IF NOT EXISTS citations JSONB;
