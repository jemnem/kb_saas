-- 008: 文档业务元数据（显示名称 + 描述）——方案 B「业务层显示名」。
-- 引擎内 doc_id = mdhash(文件名) 不可改名，改名/描述只存在业务层做展示覆盖：
-- 零重解析、即时生效、检索不受影响；副作用（引擎仍记原文件名、同名上传仍判重、
-- 描述不参与检索）由前端文案与文档说明交代。
-- 生命周期：删除文档时服务层显式清理（doc_service.delete_document），
-- kb 删除走 kb_id 外键级联——重传同名文件后显示名回落原文件名，属预期。
CREATE TABLE doc_meta (
    kb_id        UUID NOT NULL REFERENCES kb(id) ON DELETE CASCADE,
    doc_id       VARCHAR(64) NOT NULL,
    tenant_id    UUID NOT NULL REFERENCES tenant(id),
    display_name VARCHAR(200),
    description  VARCHAR(500),
    updated_by   UUID NOT NULL REFERENCES "user"(id),
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (kb_id, doc_id)
);
