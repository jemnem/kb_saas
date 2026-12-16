-- 014: kb.language（MVP7）——图谱抽取语言的 KB 级属性。
--
-- 建库时强制显式选择（'zh'/'en'，API 层必填无默认），建后不可改：引擎语言是
-- 实例级静态配置，中途换语言同一概念会劈成两个不合并的节点。
-- 引擎映射由 rag_registry 在创建实例时经 addon_params 传入
-- （'zh' → 简体中文，'en' → English）；仅实例缓存未命中时按 workspace 查一次。
-- 存量 KB 全部回填 'en'：存量图已按英文抽取（SUMMARY_LANGUAGE 缺省），
-- 标英文保持图内一致；要中文图需删文档重建。

ALTER TABLE kb
    ADD COLUMN language text NOT NULL DEFAULT 'en'
    CHECK (language IN ('zh', 'en'));
