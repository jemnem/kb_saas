-- 012: 用户级个人访问令牌（PAT，MVP6 Stage 3）——Agent 凭 Bearer PAT 直调 API。
--
-- D2 决策：user_id 粒度即"用户级 PAT"（当前一人一租户）；未来升级租户级 Key
-- 时在此表加 tenant 维度列/scope 枚举，不动既有行。
-- key_hash 存 SHA-256 hex（非 argon2）：PAT 是 256-bit 高熵随机 token，
-- 暴力枚举无意义，慢哈希只拖累每请求的鉴权查询；与 "user".password_hash
-- 的 argon2（低熵密码专用）并存不冲突。
-- prefix 存明文前 12 字符：列表页识别用，不存则无法从 hash 反推。

CREATE TABLE api_key (
    id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id      uuid        NOT NULL REFERENCES "user"(id) ON DELETE CASCADE,
    name         text        NOT NULL,
    -- scope 贯通（D6）：read_only 只读 PAT 调写端点 403 INSUFFICIENT_SCOPE
    scope        text        NOT NULL CHECK (scope IN ('read_only', 'read_write')),
    key_hash     text        NOT NULL UNIQUE,          -- sha256(明文) hex，明文永不落库
    prefix       text        NOT NULL,                 -- 明文前 12 字符，列表识别用
    created_at   timestamptz NOT NULL DEFAULT now(),
    last_used_at timestamptz,                          -- 每请求节流更新（60s 窗口）
    revoked_at   timestamptz                           -- 非空 = 已吊销，鉴权立即 401
);

CREATE INDEX idx_api_key_user ON api_key(user_id);
CREATE INDEX idx_api_key_active ON api_key(user_id) WHERE revoked_at IS NULL;
