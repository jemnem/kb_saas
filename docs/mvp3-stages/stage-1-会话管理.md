# Stage 1 — 会话管理：migration 009 + 接口 + 前端

> 拆自《MVP3功能设计方案.md》§1。决策依据：D4（完整会话表、归属用户、不补历史数据）、D5（删除会话后摘录保留）。

### 阶段目标
问答页会话历史支持**重命名**与**删除**；会话从"消息聚合出来的逻辑会话"变成**真实存储的 conversation_session 行**，归属创建它的用户；历史消息表重建并清空（不做数据补充）。

### 前置知识
- `session_id` 语义变化：从"前端传的任意字符串（uuid4().hex 兜底生成）"变为 **conversation_session.id**；提问带不存在的 session_id → 404，不再悄悄接受；
- 消息表不再存 tenant_id/kb_id/session_id 三列，改为 `conversation_id` 外键级联——删会话消息自动删；
- 标题三态：初始「新会话」→ 首条提问自动取前 30 字（`title_custom=false`）→ 用户改名（`title_custom=true`，此后不再自动覆盖）。

### 🔧 具体任务（后端）
1. **migration 009_conversation_session.sql**：见设计方案 §1.2（会话表 + 消息表重建 DROP/CREATE + 两个索引）；
2. **repos/conversation_repo.py 重写**：
   - `ensure_session(pool, tenant_id, user_id, kb_id, session_id|None)`：无 session_id 时创建会话行返回 id；有则校验归属（不存在/非本人 → None → 路由 404）；
   - `save_message(pool, conversation_id, role, content, citations=None)`（citations 列 Stage 4 再加，本阶段先留参数位或不留——按简洁原则本阶段不加）；
   - `list_recent/list_messages` 改按 conversation_id 查；
   - `list_sessions(pool, tenant_id, user_id, kb_id)`：按用户隔离，返回 `session_id/title/custom_title/msg_count/last_active_at`（title 直接取会话表，不再聚合首条消息）；
   - `rename_session`（title + title_custom=true + updated_at）、`delete_session`（行删除，消息级联）；
   - 保存用户消息时：title_custom=false 且 title='新会话' → 自动取提问前 30 字；每次保存消息更新 updated_at；
3. **services/query_service.py**：`build_context` 改为经 `ensure_session` 拿真实会话 id；`save_message` 透传新参数（服务层包装必须与仓储同步改——上轮踩坑）；
4. **routers/query.py**：
   - 新增 `PATCH /kb/{kb_id}/sessions/{session_id}`（body `{"title"}` 1–50 字去空格；空白 400；非法 422；成功返回 `{session_id,title,custom_title:true}`）；
   - 新增 `DELETE /kb/{kb_id}/sessions/{session_id}`（204；404）；
   - `list_sessions` 返回加 `custom_title`；`get_session_messages` 校验会话归属本人；
   - 提问时 session_id 存在但非本人/不存在 → 404；
5. **routers/excerpts.py**：摘录详情的来源标注——`source_session_id` 指向的会话已删除时返回"来源会话已删除"（D5，摘录本身保留）；回读消息按 (conversation_id, msg_created_at) 且校验归属本人。

### 🔧 具体任务（前端）
| 文件 | 改动 |
|---|---|
| `src/web/src/api/chat.ts` | sessionsApi 加 `rename(kbId, sid, title)`、`remove(kbId, sid)`；ChatSessionItem 加 `custom_title` |
| `src/web/src/views/Chat.vue` | 会话项 hover ✎/✕（仅已有 id 的会话）；行内编辑（复用 ExcerptVault 重命名样式）；删除确认（AppDialog）；自动标题判断改 `custom_title` 为假才替换；流式生成中删除先 abort 再调接口；删除当前会话清空对话区 |
| `src/web/src/views/ExcerptVault.vue` | 来源标注两种显示：会话在→会话标题；已删除→"来源会话已删除" |

### 边界场景（必须覆盖）
| 场景 | 处理 |
|---|---|
| 提问带不存在/非本人的 session_id | 404 |
| 改名标题空白 | 400；超 50 字 | 422 |
| 删除的是当前会话 | 清空右侧对话区（前端） |
| 被删会话生成过摘录 | 摘录保留，来源标注"来源会话已删除" |
| 同租户其他成员 | 彼此不可见，改名/删除/读历史均 404 |
| 新会话未提问就改名/删除 | 仅本地操作，不调接口 |
| 重复改名 | 覆盖；不改排序（列表按 updated_at，改名不更新 updated_at） |

### 需要实现的文件
`migrations/009_conversation_session.sql`、`src/app/repos/conversation_repo.py`（重写）、`src/app/services/query_service.py`、`src/app/routers/query.py`、`src/app/routers/excerpts.py`、`tests/integration/`（新增 test_sessions.py）、前端三文件。

### ✅ 验证方式
pytest 集成测试全绿（改名/删除/用户隔离/404/自动标题不覆盖自定义/摘录来源标注）；浏览器走查：改名后刷新仍在、删除后列表与消息消失、每人只见自己的会话。

### 常见坑
- **服务层 save_message 包装层漏透传新参数**（上轮溯源踩坑）：仓储与服务的签名必须同步；
- **前端 title 截断 20 字是展示截断**，与会话表 50 字存储上限是两回事，别混淆；
- **改名不要更新 updated_at**（否则改名把会话顶到列表最前，与"排序按最近活跃"语义冲突）；
- 消息表重建后旧 `conversation_message` 查询代码（list_recent 的 tenant/kb/session 过滤）必须全部换掉，不留兼容查询。
