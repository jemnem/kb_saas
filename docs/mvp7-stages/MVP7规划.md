# MVP7 规划：KB 语言属性（图谱抽取语言）

> 来源：《docs/待解决问题.md》2.6「图谱抽取语言默认英文」。2026-12-16 三项决策已由用户拍板。
> 本 MVP 为配置/数据层改动，无新交互页面，**不做原型**，规划轻量化（单文档 + 三 Stage）。

## 一、问题回顾

中文文档入库后，图谱实体名、关系描述、关键词全按英文输出。根因（已查实，lightrag-hku 1.5.8）：抽取输出语言是引擎配置项，不自动跟随文档语言——三级回退 `addon_params.language` → 环境变量 `SUMMARY_LANGUAGE` → 内置默认 `"English"`。当前实例创建未传 `addon_params`，命中默认英文。

连带影响：问答溯源锚点跨语言不命中（待解决问题 2.0 表 #3）——中文回答里匹配不到英文实体名。本 MVP 落地后中文 KB 的实体名与中文回答一致，该问题对中文 KB 天然改善。

## 二、决策定稿

| # | 决策 | 内容 |
|---|---|---|
| D1 | 语言是 KB 级属性，建 KB 时强制显式选择 | 两档：中文 / English；前端无默认值不选不能提交，API 字段必填（无服务端默认） |
| D2 | 建后不可改 | 编辑接口不暴露 language；产品语义：改语言 = 重建 KB（引擎语言是实例级静态配置，中途换语言同一概念会劈成两个不合并的节点） |
| D3 | 存量 KB 迁移为英文（`'en'`） | 存量图（读书会等）已按英文抽取，标英文保持图内一致；存量 KB 要中文图需删文档重传（不做自动重建工具） |
| D4 | DB 存代码、引擎映射 | `kb.language` 存 `'zh' | 'en'`；引擎 `addon_params.language`：`'zh' → "简体中文"`，`'en' → "English"`（引擎 prompt 直接用该值做输出语言指令） |
| D5 | 接线走 TenantScope | `tenant_workspace` 依赖已加载 kb 行 → `TenantScope` 增加 `language` 字段；`rag_registry.get(workspace, language)` 仅在**首次创建实例**时用它构造 `addon_params`，实例缓存后语言固化——天然满足「KB 内全生命周期统一」 |
| D6 | 不做清单 | 不做多语言档位扩展（真多语言按 KB 拆）；不做存量英文图重建工具；不做语言切换迁移 |

事实澄清：语言只影响**抽取 prompt 的输出语言指令**，不影响向量空间/分词，与 embedding 基线（2.2）无关。

## 三、方案设计

### 3.1 数据模型（migration 014）

```sql
ALTER TABLE kb ADD COLUMN language TEXT NOT NULL DEFAULT 'en';  -- 存量即 D3
CHECK (language IN ('zh', 'en'))
```

DB 层 DEFAULT `'en'` 仅为存量回填兜底；API 层 language 为必填（Pydantic 无默认值），新建 KB 不依赖 DB 默认。

### 3.2 后端

- `KBIn` 增加 `language: Literal["zh", "en"]`（必填，缺省 422）；`create_kb` 落库；kb 列表/详情契约返回 `language`；
- `TenantScope` 增加 `language`；`rag_registry.get()` 增加 `language: str | None = None` 参数——创建实例时按 D4 映射构造 `addon_params={"language": ...}`，命中缓存时忽略（语言固化）；
- 全部调用点（graph/query/documents/excerpts）经 `scope.language` 传入，注册表无 DB 依赖，职责不扩散。

### 3.3 前端

- [KbList.vue](../src/web/src/views/KbList.vue) 建库弹窗：语言单选两档（必选，未选提交按钮禁用）；KB 卡片加语言徽标；
- `api/kb.ts` 的 `KB` 类型加 `language: "zh" | "en"`，创建参数必传。

## 四、Stage 划分

| Stage | 内容 | 交付 |
|---|---|---|
| Stage 1 后端 | migration 014 + 契约（必填/返回）+ TenantScope.language + registry addon_params + 测试 | `feat(mvp7): Stage 1 ...` |
| Stage 2 前端 | 建库弹窗语言选择 + 语言徽标 + api 类型 | `feat(mvp7): Stage 2 ...` |
| Stage 3 回归与验收 | pytest 全量 + 中文抽取实测 smoke + 手动验收 + 最终报告 + 待解决问题 2.6 回填 | `docs(mvp7): ...` |

## 五、验收标准

1. `POST /kb` 缺 `language` → 422；非法值 → 422；
2. 建 `'zh'` KB 后入库中文文档 → 图谱实体名/关系关键词为中文（手动 smoke，真实验证 LLM 抽取）；`'en'` KB → 英文；
3. 自动化断言：zh KB 创建的实例构造参数含 `addon_params={"language": "简体中文"}`；同 workspace 二次 get 不重建实例（语言只在首次生效）；
4. 存量 KB（迁移后）`language == 'en'`；
5. 编辑/重命名接口不接受 language 字段（D2 契约锁）；
6. 前端：未选语言提交禁用；创建后列表徽标正确。

## 六、执行注意（沿用 2.6 登记）

- 语言只对**之后入库的文档**生效；存量英文图要中文需重建；
- 语言必须 KB 内全生命周期统一（D2 的根由）；
- 语言是实例级静态配置，不支持按文档动态切换。
