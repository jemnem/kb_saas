-- 002: 刷新令牌表（Stage 4）——服务端存储是"可吊销 + 轮换作废防重放"的前提。
-- 用 opaque 随机串而非 JWT：签发后的 JWT 服务端管不着，作废无从谈起。

CREATE TABLE refresh_token (
    id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id     uuid NOT NULL REFERENCES "user"(id) ON DELETE CASCADE,
    -- SHA-256(明文令牌)：明文只在签发响应出现一次，服务端永不落盘
    token_hash  text NOT NULL UNIQUE,
    expires_at  timestamptz NOT NULL,
    created_at  timestamptz NOT NULL DEFAULT now(),
    -- 轮换标记：刷新成功即写 used_at，旧令牌再次出现直接拒绝（防重放）
    used_at     timestamptz,
    -- 主动吊销（登出全端、发现盗用清空会话）
    revoked_at  timestamptz
);

-- 登录/刷新主路径按哈希查令牌（UNIQUE 已建索引，无需重复建）
-- 按 user 清会话（登出、盗用响应）走这个
CREATE INDEX idx_refresh_token_user ON refresh_token(user_id);
