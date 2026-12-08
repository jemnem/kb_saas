-- 001_init.sql —— 元数据基线：tenant / kb / user 三张业务表。
--
-- 原则：
-- - 业务表只放"客户/库/用户"名册，不放文档原文、向量、图谱——那是 LightRAG
--   PG 存储的地盘，业务表只通过 kb.workspace 与引擎对接。
-- - 主键用 UUID（gen_random_uuid 为 PG13+ 内置）：多租户 SaaS 的 id 会出现在
--   URL/日志里，自增序号会泄露业务量。
-- - 删除策略用 RESTRICT：禁删还有 kb 的租户，防误删级联清空数据；真要删走
--   业务流程（先删库再删租户），不让 DB 帮我们做静默清理。

-- 迁移登记表：migrate 脚本用它保证每个迁移文件只执行一次
CREATE TABLE IF NOT EXISTS schema_migrations (
    id          integer PRIMARY KEY,
    name        text        NOT NULL,
    applied_at  timestamptz NOT NULL DEFAULT now()
);

-- 租户：数据与配额的收口单位（企业 / 读书会 / 隐式默认租户均适用）
CREATE TABLE tenant (
    id         uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    name       text        NOT NULL,
    -- active 开通 / suspended 暂停（欠费、违规）/ closed 注销；只停不删
    status     text        NOT NULL DEFAULT 'active'
               CHECK (status IN ('active', 'suspended', 'closed')),
    -- 配额用 jsonb：字段随产品演进（库数/存储量/月调用次数），不改表结构
    quota      jsonb       NOT NULL DEFAULT '{}',
    created_at timestamptz NOT NULL DEFAULT now()
);

-- 知识库元数据：workspace 是与 LightRAG 引擎对接的唯一桥梁
CREATE TABLE kb (
    id         uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id  uuid        NOT NULL REFERENCES tenant(id) ON DELETE RESTRICT,
    -- 全局唯一：workspace 直接决定引擎的存储命名空间，重复即串库
    workspace  text        NOT NULL UNIQUE,
    name       text        NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    -- 同一租户内不重名，避免用户在列表里混淆两个库
    UNIQUE (tenant_id, name)
);

-- 用户：登录身份 + 角色，tenant_id 表明"属于哪个收口单位"
CREATE TABLE "user" (
    id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id     uuid        NOT NULL REFERENCES tenant(id) ON DELETE RESTRICT,
    username      text        NOT NULL UNIQUE,
    -- user 是 SQL 保留字，表名必须带引号；role 枚举与 Stage 4 RBAC 对齐
    role          text        NOT NULL DEFAULT 'member'
                  CHECK (role IN ('owner', 'admin', 'member', 'viewer')),
    -- 只存哈希（bcrypt/argon2 产物），明文密码永不落库
    password_hash text        NOT NULL,
    created_at    timestamptz NOT NULL DEFAULT now()
);

-- 常用查询路径的索引：Stage 5 的所有列表页都走"按租户过滤"
CREATE INDEX idx_kb_tenant       ON kb(tenant_id);
CREATE INDEX idx_user_tenant     ON "user"(tenant_id);
CREATE INDEX idx_tenant_status   ON tenant(status) WHERE status <> 'active';
