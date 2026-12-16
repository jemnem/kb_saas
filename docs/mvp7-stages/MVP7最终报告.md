# MVP7 最终报告：KB 语言属性（图谱抽取语言）

> 分支 `feature/mvp7-kb-language`；规划见《[MVP7规划.md](./MVP7规划.md)》；2026-12-16 完成 Stage 1~3。
> **未合并 main**（按用户要求，等手动验收后再合）。

## 一、交付对照

| 规划项 | 交付 | 提交 |
|---|---|---|
| migration 014：`kb.language text NOT NULL DEFAULT 'en'` + CHECK('zh','en')（含 down） | ✅ [014_kb_language.sql](../../migrations/014_kb_language.sql) | 9ae934b |
| D1 语言必填契约（无默认值） | ✅ `KBCreateIn.language: Literal["zh","en"]`；缺省/非法 422 | 9ae934b |
| D2 建后不可改 | ✅ 无任何接口暴露 language 修改（契约即锁） | 9ae934b |
| D3 存量回填英文 | ✅ 迁移 DEFAULT 'en'；读书会等存量 KB 标英文保持图内一致 | 9ae934b |
| D4 语言映射 | ✅ `_ENGINE_LANGUAGE`：'zh'→简体中文 / 'en'→English（[rag_registry.py](../../src/app/rag_registry.py)） | 9ae934b |
| D5 引擎接线 | ✅ 方式修订（见下节） | 9ae934b |
| D6 不做清单 | ✅ 未做扩展档位/存量重建工具/切换迁移 | — |
| 前端建库弹窗语言必选 + 卡片徽标 | ✅ [KbList.vue](../../src/web/src/views/KbList.vue) | 39e948c |
| 回归 + 中文抽取 smoke + 文档回填 | ✅ 本次 | 本提交 |

## 二、实现与规划的差异（D5 修订）

规划 D5：TenantScope 携带 language、全部调用点经 `scope.language` 传入。实现时查实调用点共 **14 处**，且 query_service 后台 job 脱离请求上下文（job 行只有 workspace）——逐点传参既有遗漏风险（漏一处 = 该 KB 实例静默英文）又侵入 job 管线。

改为：**RagRegistry 注入 `language_lookup`**（main.py 装配 lambda → `kb_repo.get_language_by_workspace`），`get()` 仅在实例缓存未命中时按 workspace 查 kb.language（唯一索引，一个实例一次）映射 addon_params；缓存后语言固化。单源真值在 DB，REST / MCP / 后台 job 任何路径都不会漏。单测 `test_language_fixed_on_reuse` 锁「lookup 改口也不重建实例」（语言漂移回归锁）。

D1~D4、D6 与规划无差异。

## 三、验收标准对照（规划第五节 6 条）

1. `POST /kb` 缺 language → 422；非法 `fr` → 422 ✅（`test_kb_language_contract`）
2. zh KB 入库中文文档 → 实体/关键词中文 ✅（smoke 实测：**17 实体 / 19 关系，14/17 实体、19/19 关键词中文**；样例：星尘科技、知源知识库引擎、西湖大学、认知计算实验室、李明、陈磊、知源2.0……3 个非中文实体为纯时间/数字节点，正常）
3. 实例构造参数断言 + 二次 get 不重建 ✅（[test_rag_registry.py](../../tests/unit/test_rag_registry.py) 4 例）
4. 存量 KB `language == 'en'` ✅（迁移 DEFAULT 'en'）
5. 编辑接口不接受 language ✅（无编辑接口，重命名等接口不含该字段）
6. 前端未选语言提交禁用 + 徽标 ✅（创建按钮 `:disabled="creating || !form.language"`；徽标 zh 绿 / en 蓝）——**UI 走查留手动验收**

## 四、测试

- pytest 全量 **129 passed**（原 124 + 注册表单测 4 + 语言契约集成 1；15 处 `POST /kb` 测试载荷补 language）
- `vue-tsc -b` 通过
- smoke：[check_mvp7_language.py](../../tests/check_mvp7_language.py)（真实 HTTP + 真实 LLM：注册 → zh KB → 中文文档 → processed → 图谱中文断言 → 删库清理）**6/6**
- 环境变更：.env 追加 `EMAIL_CODE_DEBUG_PLAINTEXT=1`（smoke 回读验证码，dev-only 开关，代码侧 default=False 不受影响）

## 五、遗留与提醒

- **未合并 main**：等用户手动验收（建库弹窗语言选择、卡片徽标、既有功能回归）。
- **阶段空窗提醒**：分支上后端要求 language 必填，旧前端会 422——前后端同仓同分支部署即自洽，勿单端发布。
- 2.0 表 #3 锚点跨语言：中文 KB 新入库文档天然改善；存量英文图 KB（读书会）要改善需删文档重建。
- MCP6 Stage 7 遗留：公网重新部署后复测 ax registration-timing（与本 MVP 无关，仍挂起）。
