# Stage 1 — 片段收藏 → 独立摘录文档：后端与接口

> 本文拆自《[MVP2功能设计方案-修正版.md](MVP2功能设计方案-修正版.md)》功能一 §1.1~1.4；本阶段为收藏链路的**后端部分（数据与接口）**，前端交互见 [stage-2-摘录收藏前端与联调.md](stage-2-摘录收藏前端与联调.md)；上一阶段未过关不要进入本阶段。

### 阶段目标
打通摘录的**数据层与接口层**（migration / 仓储 / 路由 / 集成测试），不含前端。核心概念转变：收藏对象从"会话标记"变为**独立存储的摘录文档（excerpt）**——个人资产（user_id 归属），完全脱离原会话，删会话不影响摘录。

### 前置知识
- 概念模型：摘录 = 用户从会话挑选的一条或多条消息，按时间正序整合成的 Markdown 文档；`source_msg_refs` 只做展示性溯源（"来自会话 X 第 3-5 轮"），**不做外键级联——解耦是有意设计**。
- 权限沿用 `tenant_workspace` 依赖 + user_id 隔离：同一租户内他人不可见（个人资产非租户共享资源）。
- 服务端回读消息整合 Markdown，**以服务端回读为准，防前端篡改**。

### 🔧 具体任务
1. **migration 007_excerpt.sql**（建表见修正版方案 §1.2，索引 `idx_excerpt_user(tenant_id, user_id, kb_id, updated_at DESC)`；编号说明：旧溯源阶段的 007_citations.sql 已随 rollback 移除，007 编号空闲，摘录表用 007）；
2. **仓储层** `repos/excerpt_repo.py`：CRUD + 分页列表（一律带 `tenant_id + user_id` 过滤）；
3. **路由层** `routers/excerpts.py`（服务层内联，无复杂业务规则不单开 service）：五个接口 + 边界校验（见下表）。

### 边界场景（必须覆盖）
| 场景 | 处理 |
|---|---|
| 生成中的轮次 | 不进入弹窗（该轮未完成） |
| 保存前 0 轮选中 | 提示至少勾选 1 轮 |
| 单条摘录上限 | 轮数 ≤ 50 / 内容 ≤ 100KB，超限提示拆分 |
| 收藏数量软上限 | 100 条/用户，超限提示 |
| PATCH 含 content | 返回 422（快照语义，第一阶段仅 title 可改） |
| 跨用户访问他人摘录 | 404（user_id 隔离，不暴露存在性） |
| 删除来源会话 | 摘录不受影响（解耦设计，写入文案） |

### 需要实现的文件或模块
| 文件 | 职责 |
|---|---|
| `migrations/007_excerpt.sql` | excerpt 表 + 索引（007 编号已随溯源 rollback 释放） |
| `src/app/repos/excerpt_repo.py` | 摘录表访问 |
| `src/app/routers/excerpts.py` | 五组接口（服务逻辑内联） |
| `tests/integration/` 集成测试 | 五接口 + 边界 + 跨用户 404 断言 |

### 关键接口清单
| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/kb/{kb_id}/excerpts` | body: `{title?, messages:[{session_id, msg_created_at, seq}]}`；服务端回读消息整合 Markdown；title 缺省生成默认标题 |
| GET | `/kb/{kb_id}/excerpts` | 本人摘录列表（分页） |
| GET | `/kb/{kb_id}/excerpts/{id}` | 详情（只读快照） |
| PATCH | `/kb/{kb_id}/excerpts/{id}` | 仅允许 title；含 content 返回 422 |
| DELETE | `/kb/{kb_id}/excerpts/{id}` | 删除 |

### ✅ 验证方式
pytest 集成测试全绿（五接口 + 422 / 越界 / 跨用户 404 / 上限断言）。前端链路与联调见 [stage-2-摘录收藏前端与联调.md](stage-2-摘录收藏前端与联调.md)。

### 常见坑
- **前端传内容后端照单全收**：摘录内容必须服务端按 `source_msg_refs` 回读生成，否则前端篡改/消息已变都会产生脏快照。
- **忘记 user_id 过滤**：excerpt 是个人资产，仓储层任何查询漏掉 user_id 就变成租户内共享，越权暴露。
- **PATCH 全字段放行**：第一阶段 title 是唯一可改字段，模型层就要收紧，别靠前端隐藏入口。

### 📖 学习重点
能说清后端三层的职责边界：**模型层收紧**（PATCH 只放行 title，非法字段 422 在入口拦截）、**仓储层隔离**（个人资产查询一律带 tenant_id + user_id 过滤）、**服务层回读防篡改**（摘录内容由服务端按 source_msg_refs 回读生成，不信任前端传参）。以及：摘录为什么是"拷贝 + 展示性引用"而非外键关联？

## 实现记录

> 2026-12-13 完成并验收通过：pytest 16/16（新增 tests/integration/test_excerpts.py 3 例：CRUD 全流程含分页、同租户跨用户 404、边界 4 项），主库 migration 007 已应用。

### 实际实现与文档差异
- **kb_id 外键加 `ON DELETE CASCADE`**（文档 schema 未写）：与 conversation_message 口径一致，否则删知识库会撞外键变 500。摘录随 kb 级联删除，"删会话不影响摘录"的解耦语义不受影响（解耦指 session 层）。
- **轮数上限的落点**：`messages` 引用条数 ≤ 100（50 轮 × 一问一答两条）由 Pydantic `Field(max_length)` 在入口 422；内容 ≤ 100KB 在服务端回读整合后按 UTF-8 字节数判 400（提示拆分）——内容大小只有回读后才知道。
- **消息定位**：引用按 `(session_id, msg_created_at)` 精确匹配回读，`seq` 仅用于排序与展示性溯源（`source_msg_refs` 存 `{msg_role, msg_created_at, seq}`）。任一引用落空 → 400"来源消息不存在或已变化"，防脏快照。
- **默认标题**：`收藏 · {首条用户消息[:14]} · HH:mm`，会话标题取首条用户消息（与会话列表接口口径一致）。
- **列表接口不带 content 正文**（只回 `content_chars`），100KB 级快照不整页拖回；详情接口才带全文。
- **多会话引用**：API 允许 refs 跨 session，此时 `source_session_id` 置 NULL（原型只支持单会话收藏）。

### 踩坑：schema_migrations 残留登记挡住 007
- 溯源 rollback（commit 253d716）只删了 `007_citations.sql` 文件，主库 `schema_migrations` 里 name=007_citations.sql（id=7）的登记行还在；migrate.py 按数字 id 判重 → 007_excerpt 被误判"已应用"但表实际未建（excerpt 表 to_regclass 为 None）。
- 处理：DELETE 残留登记行 → 重跑 migrate.py 正常应用。教训：**回退 migration 文件时必须同步清理主库登记行**，"删文件"不等于"删登记"。

### 实测边界行为
- 0 轮选中（空 messages）→ 422；PATCH 含 content → 422（`extra="forbid"` 入口拦截）；引用落空 → 400；内容超 100KB → 400（含"拆分"提示）；收藏达 100 条/用户 → 400（含"清理"提示）；同租户跨用户读/改/删他人摘录 → 全部 404。
