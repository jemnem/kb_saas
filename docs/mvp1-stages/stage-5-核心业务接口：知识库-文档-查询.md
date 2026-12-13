# Stage 5 — 核心业务接口：知识库 / 文档 / 查询

> 本文拆自《[从0搭建SaaS系统-学习与搭建路径.md](../从0搭建SaaS系统-学习与搭建路径.md)》。全局技术选型基线、九阶段路线图与协作方式见主文档；上一阶段未过关不要进入本阶段。

### 阶段目标
实现 Stage 0 定下的那条闭环，把前面所有组件串起来。**这是横向跑通的最后一站**，做完这个阶段，你已经有一个"功能完整但没有测试和界面"的 SaaS 后端。

### 前置知识
- 分层协作：路由（控制器）→ 服务（业务规则）→ 仓储（数据访问），引擎调用封装在服务层。
- 幂等：同一请求重复执行结果一致；背压：下游忙时让上游慢下来（429）。

### 🔧 具体任务
按分层实现四组接口：

1. **知识库**：创建/列表/删除。创建时在业务表建 `kb` 记录并分配 `workspace`。
2. **文档**：上传入库（走引擎的入库方法）、列表、**状态查询**、删除。
3. **查询**：调用引擎检索，**SSE 流式**返回答案，带该用户会话历史。
4. **配额与限流**：在网关侧按租户限流（超了 429），保护模型预算——这是 SaaS 的生命线。

分层的职责边界（务必守住）：

```
┌──────────────────────────────────────────────────────────────┐
│ 控制器 routers/                                                │
│   解析请求 → 校验 → 调服务 → 格式化响应                          │
│   不写业务规则，不碰数据库                                       │
└──────────────────────────────┬───────────────────────────────┘
                               ▼
┌──────────────────────────────────────────────────────────────┐
│ 服务层 services/                                               │
│   业务规则与编排：调实例注册表拿实例 → 调引擎入库/检索 → 配额判定   │
└──────────────┬───────────────────────────────┬───────────────┘
               ▼                               ▼
┌──────────────────────────────┐  ┌──────────────────────────────┐
│ LightRAG 实例（引擎）           │  │ 仓储层 repos/                  │
│   入库/检索/删除、状态事实源      │  │   业务表：tenant / kb / user   │
│   并发上限在这一层              │  │   避免 N+1，多步写入放事务       │
└──────────────┬───────────────┘  └──────────────┬───────────────┘
               └───────────────┬─────────────────┘
                               ▼
┌──────────────────────────────────────────────────────────────┐
│ 共享存储底座  PostgreSQL（四类存储 + pgvector）+ 对象存储（原文件）│
│   按 workspace 行过滤自动生效；服务层不直接写这些表                │
└──────────────────────────────────────────────────────────────┘
```

### 需要实现的文件或模块
| 文件 | 职责 |
|---|---|
| `app/routers/kb.py` | 知识库路由 |
| `app/routers/documents.py` | 文档上传、列表、状态、删除 |
| `app/routers/query.py` | 查询路由（SSE 流） |
| `app/services/kb_service.py` | 知识库业务规则 |
| `app/services/doc_service.py` | 入库编排、幂等去重 |
| `app/services/query_service.py` | 检索编排、会话历史注入、配额 |
| `app/repos/kb_repo.py` / `user_repo.py` | 业务表访问 |

### 关键接口或页面（本期接口清单）
| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/kb` | 创建知识库（admin） |
| GET | `/kb` | 列出当前客户的知识库 |
| DELETE | `/kb/{id}` | 删除知识库（admin） |
| POST | `/kb/{id}/documents` | 上传文档入库 |
| GET | `/kb/{id}/documents` | 文档列表 |
| GET | `/documents/{id}/status` | 处理状态 |
| DELETE | `/documents/{id}` | 删除文档 |
| POST | `/kb/{id}/query` | 问答（SSE 流） |

### ✅ 验证方式
用 curl 或调试工具跑完整闭环：建库 → 上传一个 PDF → 轮询状态到完成 → 提问看到流式答案 → 删除文档 → 再问确认答不出来。全程令牌有效、租户归属正确。

### 常见坑
- **409 状态冲突**：文档还在处理时又收到重复上传，靠文档 ID 幂等去重，状态没推进就跳过。
- **429 限流**：超配额要返回 429，不是 500；限流和"用户有没有权限"是两码事。
- **删除一致性**：删文档要清向量、图、KV、状态、原文件；实体常被多文档共享，按引用判断能不能真删。引擎有护栏，但失败要靠状态重试推进。
- **在路由里直接调引擎**：绕过服务层会让配额、幂等、会话逻辑没地方放。

### 📖 学习重点
能说清每层的职责边界、为什么控制器不写业务、为什么配额属于服务层而非认证层。能独立讲出"一条查询请求从进来到返回经过哪些模块"。

## 实现记录（2026-12-09 完成）

### 增量：文档显示名/描述（doc_meta，2026-12-13）

前端文档管理「提问」按钮改为「编辑」（用户反馈：提问无必要，编辑文档信息才有用）。方案 B「业务层显示名」落地：
- **migration 008_doc_meta**：`doc_meta(kb_id, doc_id)` 主键，display_name VARCHAR(200) / description VARCHAR(500)，kb 删除外键级联；
- **PATCH /kb/{kb_id}/documents/{doc_id}/meta**：部分更新（model_fields_set 组装 patch，显式 null/空白串 = 清除），走 tenant_workspace 多租户防线 + 引擎内存在性校验（404 与越权不可区分）；
- **列表合并**：list_documents 增 pool/kb_id 参数，doc_meta 批量查合并 display_name/description，meta 缺失回落引擎原文件名；
- **删除同步**：delete_document 成功分支清 doc_meta（重传同名文件 doc_id 相同，不继承旧名）。

**设计要点（方案对比）**：引擎 doc_id = mdhash(文件名) 不可改名——真改名需删+重传（重解析烧钱、图谱引用清空、配额消耗），故改名/描述只存业务层做展示覆盖，零重解析即时生效。已知副作用（UI 文案交代）：引擎内仍记原文件名（同名上传仍判重、详情摘要显示原名）、描述不参与检索、删除即清 meta（失败重试先删后传会丢显示名，属预期）。
测试：tests/integration/test_doc_meta.py 5 例（全周期/404/校验 400+422/跨租户 403/删除清理），入队只写状态行零 LLM 成本，pytest 全量 31/31。

**二次定稿（2026-12-13 用户拍板）**：①文档管理列表定稿为 **6 列：显示名称（下挂文件名称灰色 mono 副行）/描述/状态/解析进度/上传时间/操作**——文件名称是引擎锁定的只读信息，不作独立列；②编辑弹窗文件名称为**只读字段**（引擎锁定说明：doc_id=mdhash(文件名)，改名需删+重传）；③**回答引用保持文件名称不动**（用户决策，推翻此前"引用标签用显示名"的讨论——引用指向引擎事实，名称维持引擎原文件名，溯源重启时同样用文件名称）。mvp2-prototype.html 已同步。

**渲染修复（同日，用户报告列表渲染问题）**：7 列挤压 + `.table-wrap` 原 `overflow:hidden` 导致窄/中视口下列被压成竖排字、操作列不可见。修复：`table-layout:fixed` + `min-width:860px` + `.table-wrap` 改 `overflow-x:auto` + `th white-space:nowrap`；单元格省略在 fixed 布局下直接生效（-webkit-line-clamp 在 table-cell 会破坏行高一致性，弃用）；上传时间降为分钟粒度（秒无信息量，列宽内完整显示）。教训：**多列表格必须配横向滚动兜底，纯 overflow:hidden 会静默吞列**。

分 6 步实现并逐步验证，端到端闭环脚本 `tests/check_stage5_e2e.py`（注册→建库→上传 PDF→轮询→SSE 提问→删文档→再问确认答不出→删库）7 步全过，实测数据已清理。

### 新增模块
| 文件 | 职责 |
|---|---|
| `routers/kb.py` / `documents.py` / `query.py` | 三组接口路由（解析/校验/调服务，不写业务规则） |
| `services/kb_service.py` | 名称校验、workspace 生成、删库编排（先清引擎再删业务行） |
| `services/doc_service.py` | 上传编排、幂等查重、状态查询兼容层、删除结果分流 |
| `services/query_service.py` | 会话上下文构建（最近 10 条正序注入）、流式检索、回复落库 |
| `services/quota_service.py` | 日配额：单事务 UPSERT 自增 + 租户 SUM 判定，超限抛 429 自增随事务回滚 |
| `repos/kb_repo.py` / `conversation_repo.py` | 业务表访问 |
| `migrations/003~005` | 会话消息表；用量计数表（主键 tenant/day/kind/**user**，成员级留痕） |
| `ratelimit.py` | PG 窗口表限流器（migration 006）：固定分钟窗口 UPSERT，跨实例共享账本、云上自动扩容安全；被拒请求随事务回滚撤销计数，窗口翻转顺带清过期行（免定时任务）。query/upload 均挂限流（`RATE_LIMIT_*_PER_MINUTE`）。规模升级路径见 MVP1 待解决 #5 |

### 关键设计决策
1. **workspace 由服务层生成（uuid4.hex），绝不出现在请求参数和响应体**——它是引擎存储命名空间，结构上不可伪造，归属链 kb_id → 查 kb 行 → 校验租户 → 推导 workspace。**创建时机分两层**：`POST /kb` 只生成字符串随 kb 行一并 INSERT（约 15ms，无任何物理存储）；引擎实例/存储行在第一次引擎操作（上传/查询）触发 `registry.get(workspace)` 时才懒创建——workspace 物理上是所有 LIGHTRAG 表的分区列，天然无需初始化。
2. **建库/删库 admin-only 的角色语义**：kb 是配额与成本的容器，"建库 = 开通资源"类决策收在管理员手里（同构 GitHub org 只有 owner 建 repo）。隐式租户模式下个人用户注册即 owner（无感），团队租户成员只拿 member（用库不建库）——一条规则覆盖个人与协作两种场景，且防止 member 绕开管理面无限开新容器。将来多成员自助建库做成套餐级权限开关（如 `can_create_kb`）即可，模型不动。
3. **状态事实源 = 引擎 DOC_STATUS 表**，业务表不冗余状态；文档归属靠 workspace 结构推导，不建文档业务表。
4. **幂等键 = 文件名 mdhash**（引擎固定 doc_id 生成规则），同名任何状态均判重，重传返回现状。
5. **后台入库/删除/查询全程包在 `registry.busy(workspace)`**——引擎处理耗时分钟级，不标 busy 会被空闲淘汰在处理中途 finalize 实例。
6. **删除结果分流**：引擎 `adelete_by_doc_id` 同步编排返回 success/not_found/not_allowed/fail 四态，服务层分别映射 204/404/409/409；共享实体护栏由引擎保证（按剩余文档重建引用），失败文档标 DELETING，重试 = 再调一次删除。`delete_llm_cache=True` 一并清抽取缓存。
7. **SSE 事件协议**：meta（下发 session_id）→ token×N → done/error；HTTP 头发出后错误只能用事件告知。落库时序：meta 后即存 user 消息，流结束存 assistant；客户端断开（CancelledError/GeneratorExit，BaseException 子类，`except Exception` 接不住）保存已产出部分后原样上抛。
8. **配额两层防线**：限流（突发，内存滑动窗，键=tenant_id）→ 日配额（PG 持久，请求开始即计，宁严勿松）。计数行带 user_id 留审计线索，判定按租户 SUM。

### 引擎集成踩坑（LightRAG 1.5.8 实测）
- **流式判定按返回类型**：引擎以 `str`=非流式、`AsyncIterator`=流式判别，`unified_llm` 忽略 `stream` kwarg 会导致 stream=True 形同虚设（客户端 120s 无输出）。已按 kwarg 分流到 `unified_llm_stream`。
- **EmbeddingFunc 必须**：返回 2D numpy（引擎用 `.ndim`/`.shape`）；包装函数须模块级 + partial（绑定方法被引擎 deepcopy 时不可 pickle）；embedding 客户端与 LLM 客户端分离（.env 的 EMBEDDING_BINDING_* 指向 SiliconFlow）。
- **换 embedding 模型后旧 workspace 拒绝启动**（EmbeddingBaselineMismatchError），旧库需重建；删库编排对旧模型 workspace 会失败（低频，记 MVP1 待解决 #3）。
- **引擎返回形态不稳定**：DOC_STATUS 查询/检索结果时而 dict 时而对象，doc_service/query_service 统一走兼容 helper。
- **空库查询返回 str 而非 async generator**（含 query 缓存命中场景），`stream_answer` 需兼容两种形态。
- **日志 extra 键名避开标准库保留字**：`{"message": ...}` 覆盖 LogRecord.message 导致 logging 抛 KeyError。

### 实测事实
- **`LLM_THINKING=disabled`（2026-12-09 补）**：doubao-seed 默认开深度思考是全链路延迟元凶。关思考后同题对比：2.1s/53 tokens vs 16.0s/1089 tokens；端到端复测 PDF 入库 130s→7s，首轮 SSE 查询 65s→3.3s，keyword 抽取 40.4s/3139tok→1.1s/15tok，抽取结果结构不变（3 实体 2 关系）。已确认：**抽取/关键词这类结构化任务关思考无质量损失**，仅自由生成类回答可酌情开启。
- 删除文档引擎日志完整可见：purge 实体/关系按引用判定重建或删除 → chunk 清理 → LLM 缓存清理 → 全表 0 残留。
- 删库顺序（先清引擎 13 storages drop+finalize，再删业务行）经 E2E 验证；conversation_message 随 kb 删除级联清空。
- 配额判定：自增与租户 SUM 同事务，超限 429 且自增回滚（无超卖）；跨租户隔离实测通过。
- 遗留问题统一沉淀在 `docs/MVP1待解决问题.md`（6 条：SSE 断开不完整、首 token 延迟、embedding 基线、跨库检索、限流内存化、credits 化）。
