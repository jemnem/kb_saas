# Stage 2 — 数据模型与基础组件

> 本文拆自《[从0搭建SaaS系统-学习与搭建路径.md](../从0搭建SaaS系统-学习与搭建路径.md)》。全局技术选型基线、九阶段路线图与协作方式见主文档；上一阶段未过关不要进入本阶段。

### 阶段目标
把"所有业务阶段都会用到"的地基组件写好：配置校验、错误体系、结构化日志、数据库连接、实例注册表、统一模型入口。**这一阶段不写任何 HTTP 接口**，全是内部模块。

### 前置知识
- 依赖注入的概念：上层要什么，由启动处传进去，不在内部自己 new。
- 分层的基本思路：控制器只处理 HTTP → 服务层放业务规则 → 仓储层碰数据。

### 🔧 具体任务
1. **错误体系**：定义一组类型化异常（如 `NotFoundError`、`ConflictError`、`RateLimitError`），每个带错误码和 HTTP 状态映射。
2. **结构化日志**：JSON 格式，每条带 `requestId`；不记录密码、令牌、原文。
3. **数据库**：写连接池 + 迁移脚本，第一张表是 `tenant`（客户）和 `kb`（知识库）元数据表。
4. **实例注册表**：实现"按 `workspace` 查/建/复用/释放"的字典，带空闲计时。
5. **统一模型入口**：写一个包装函数，集中做埋点、并发控制、超时、重试；**创建 LightRAG 实例时只注入它，不给用途单配函数**。

实例注册表的关键骨架（自己补齐类型、锁、计时）：

```python
class RagRegistry:
    def __init__(self, config, llm_func, embedding_func): ...
    def get(self, workspace: str) -> LightRAG:
        # TODO: 命中就续期返回；未命中就懒创建并登记
        # 创建时：workspace=..., kv_storage="PGKVStorage",
        # vector_storage="PGVectorStorage",
        # graph_storage="PGTableGraphStorage",
        # doc_status_storage="PGDocStatusStorage",
        # llm_model_func=self.llm_func, embedding_func=...
        # 然后 await rag.initialize_storages()
    async def release(self, workspace: str) -> None:
        # TODO: await rag.finalize_storages()，再从注册表移除
```

统一模型入口的关键骨架：

```python
async def unified_llm(prompt, *, system_prompt=None, history_messages=None, **kwargs):
    # TODO: 生成/透传 traceId → 记录 token/耗时/缓存命中 → 并发闸门 → 超时 → 重试
    return await call_provider(prompt, ...)   # 唯一真正发起模型调用的地方
```

### 需要实现的文件或模块
| 文件 | 职责 |
|---|---|
| `app/errors.py` | 类型化错误 + 错误码/状态映射 |
| `app/logging.py` | 结构化日志 + requestId 上下文 |
| `app/database.py` | 连接池、会话管理 |
| `migrations/001_init.sql` | `tenant`、`kb`、`user` 表（业务表基线一次定全，迁移只追加不修改） |
| `scripts/migrate.py` | 极简迁移执行器（登记表防重复，不用 alembic） |
| `app/rag_registry.py` | 实例懒创建、复用、空闲淘汰、显式释放（含 LightRAG 环境桥接） |
| `app/llm_client.py` | 统一模型入口（埋点/并发/超时/重试） |
| `tests/check_registry.py` | 注册表生命周期验收脚本（依赖真实 PG） |
| `tests/check_llm_client.py` | 统一模型入口验收脚本（含真实 API 调用） |

> 命名约定：`tests/` 下用 `check_` 前缀而非 `test_`，避免 pytest 自动收集——它们是集成验收脚本（依赖真实 PG/模型 API），不是单元测试。`scripts/` 只放运维工具（dev.sh、migrate.py）。

数据模型（最小）：

| 表 | 关键字段 | 说明 |
|---|---|---|
| `tenant` | `id`、`name`、`status`、`quota` | 客户；`status` 控制是否开通 |
| `kb` | `id`、`tenant_id`、`workspace`、`name` | 知识库；`workspace` 与引擎对接 |
| `user` | `id`、`tenant_id`、`role`、`password_hash` | 用户；`role` 供 RBAC 用 |

> 注意：文档原文、向量、图谱、状态**都在 LightRAG 自己的 PG 存储里**，不在你这几张业务表。业务表只放"客户/库/用户"这类元信息。

> 产品定位（2026-12-08 确认）：保留 `tenant` 作为通用的"数据与配额收口单位"——覆盖企业、读书会等多人共享、个人自用场景。注册流程采用**隐式租户**模式：注册即自动创建默认租户（owner 是自己），个人用户无感知，后续加邀请功能即可升级为协作空间，表结构零迁移。建 `user` 表 ≠ 实现账号体系（登录/RBAC 在 Stage 4），建表放这里只是因为迁移文件只追加不修改，基线一次定全更干净。

### 关键接口或页面
无 HTTP 接口。用一段验收脚本（`tests/check_registry.py`，另有 `tests/check_llm_client.py` 验证统一模型入口）验证组件行为即可。

### ✅ 验证方式
- 脚本连续两次 `get("demo")` 拿到**同一个**实例对象；`release` 后再 `get` 拿到新对象。
- 用统一模型入口发一次查询，日志里能看到一条带 `traceId`、耗时、token 的记录。
- 模拟一个用途不配独立函数，确认调用确实回退到了 `unified_llm`（打印计数验证）。
- 断网时模型调用按你设的超时抛错，不无限挂住。

### 常见坑
- **密钥硬编码**：全部进 `.env`，只提交 `.env.example`。
- **日志没有 requestId**：出问题无法把跨模块日志串起来。
- **实例不释放**：引擎无自动回收，空闲淘汰时必须 `finalize_storages()`；正在入库的实例不能被淘汰。
- **埋点又漏了**：一旦给某个用途单独配了函数，调用就不走你的统一入口——坚持"只注入一个"。
- **业务表越权存文档内容**：别把原文塞进 `kb` 表，那是引擎的地盘。

### 📖 学习重点
能回答：为什么要三层架构？依赖注入解决了什么？实例为什么是"运行句柄不是数据"？埋点为什么必须收敛到一个入口？这四条理解透了，Stage 3 之后会非常顺。

---

## 实现记录（2026-12-08，已全部实现并验收通过）

本节是各任务落地时的设计决策、实测发现与踩坑记录，供日后追溯。

### 各任务的设计决策与理由

| 任务 | 关键决策 | 为什么 |
|---|---|---|
| ① 错误体系 | 错误体系排第一个做 | 后续每个模块都要"往里抛错"，地基不先立好，后面只能抛裸 Exception |
| ① 错误体系 | 服务层抛类型、HTTP 层做映射（`code`/`status` 挂类属性） | 业务代码不碰 HTTP 概念；Stage 3 全局处理器只认识 `AppError` 一个基类 |
| ① 错误体系 | `code` 是 API 契约不可改名，`message` 可随时改 | 客户端程序化判断靠 code；越权统一回 403 而非 404，防止靠状态码探测他人租户资源 |
| ② 结构化日志 | requestId 用 `contextvars` 存，不用参数层层透传 | 下游模块零改动自动带上下文；异步并发各持各值不串 |
| ② 结构化日志 | 脱敏做两层：键级（password/token/api_key）+ 值级（>2000 字符截断） | 值级截断挡的是 prompt/文档原文整段进日志——靠调用方自觉守不住，格式化器兜底 |
| ② 结构化日志 | `extra` 字段平铺到 JSON 顶层而非嵌套 | 日志消费方是 jq/日志平台，`jq 'select(.workspace=="demo")'` 直接可用 |
| ③ 数据库 | UUID 主键（`gen_random_uuid`） | id 会出现在 URL/日志里，自增序号泄露业务量 |
| ③ 数据库 | `workspace` 全局 UNIQUE；外键 `ON DELETE RESTRICT` | workspace 重复即串库；RESTRICT 防止级联静默清空数据，删除走业务流程 |
| ③ 数据库 | `quota` 用 jsonb | 配额维度随产品演进（库数/存储/调用次数），加字段不改表 |
| ④ 注册表 | per-workspace 锁串行化"检查-创建-登记" | 并发 `get` 同一 workspace 会创建两个实例写同一命名空间；锁条目永不删除（删锁会让等待者拿到新锁，锁失效） |
| ④ 注册表 | 空闲淘汰双保险：快照筛 `busy==0` → `release(force=False)` 持锁复查 | 快照到释放之间恰好开始入库的实例也会被跳过；入库中 `finalize_storages` 会留下半写状态 |
| ④ 注册表 | `working_dir` 显式指定 | 引擎默认 `./rag_storage` 随启动目录漂移，且 PG 模式下仍用它放文件锁 |
| ⑤ 模型入口 | traceId 与 requestId 解耦 | 一个请求触发 N 次模型调用，每次调用独立 traceId，日志里两者同现可双向关联 |
| ⑤ 模型入口 | 重试只针对瞬时故障（超时/连接/429/5xx） | 鉴权/参数错误重试只会重复同样的错还多花 token，立即失败 |
| ⑤ 模型入口 | 缓存命中只记供应商侧 `cached_tokens` | LightRAG 自身 LLM 缓存在调用本函数之前已生效，命中根本到不了这里 |

### LightRAG 1.5.8 实测事实（写代码前逐项验证过）

- PG 存储读环境变量 `POSTGRES_HOST/PORT/USER/PASSWORD/**DATABASE**`（不是 compose 的 `POSTGRES_DB`），默认 `localhost:5432`。`rag_registry._apply_pg_env()` 负责 `DATABASE_URL` → 这套变量的桥接。
- **`POSTGRES_WORKSPACE` 是"重映射覆盖"**：一旦设置，所有实例被重映射到同一空间（串库事故）。`config.py` 的 FORBIDDEN_KEYS + 注册表双重防御。
- 图存储用 `PGTableGraphStorage`（1.5.x 推荐实现，纯 PG 表）：`PGGraphStorage` 依赖未安装的 Apache AGE 扩展，**这是替代关系不是缺陷，不需要装 AGE 解决**——装 AGE 要换掉官方镜像自行编译，换不来 MVP 需要的能力；两者实现同一 `BaseGraphStorage` 接口，Stage 5 业务代码对选择无感。重新考虑的唯一信号：单库图谱规模大到表查询明显变慢，且届时优先评估 Neo4j/Memgraph 实现而非 AGE。
- `EmbeddingFunc` 必须带 `model_name`，否则向量表无模型后缀——将来换嵌入模型会新旧混表。
- `ClientManager` 是进程级共享 PG 连接池（默认上限 50，按引用计数增减）：实例多不直接等于连接爆炸，实例的主要持有成本是内存。
- 引擎会在业务库里自建 `LIGHTRAG_*` 表（文档/向量/图谱/状态），这是"引擎自有存储"的预期落点，业务表不越权。

### 实例释放的时机（详细语义）

| 时机 | 触发者 | 条件 |
|---|---|---|
| 空闲淘汰 | 后台 reaper（默认 30s 一轮） | `busy == 0` 且空闲 > 5 分钟 |
| 业务显式释放 | Stage 5 服务层 | 删除知识库、租户停开通 |
| 进程关闭 | Stage 3 lifespan 关闭段 | 优雅停机后 `close_all()` |

实例数是**活跃集问题**：常驻实例 ≈ 最近 5 分钟用过的库数，与总库数无关。Stage 5 纪律：所有引擎操作（入库/长查询）必须包在 `registry.busy(workspace)` 里——短查询靠 `get` 续期，长操作靠 busy 标记。

### 实际踩过的坑（比文档预设的坑更具体）

- **本地 `.env` 端口 5432**：`.env.example` 和容器都是 5433，本地 `.env` 却是 Stage 1 遗留的 5432——直接建池会连到不存在的库，报错难懂。改环境变量后务必核对 `.env` 与 `.env.example` 一致。
- **openai SDK 自带 2 次内部重试**：与统一入口的重试叠加，最坏 2×(1+2)=9 次请求。修复：`AsyncOpenAI(max_retries=0)`，重试策略只归统一入口管。
- **extra 键级脱敏遗漏**：敏感键检查只写在 `_redact` 内部，而 `extra` 的键在 `format()` 展开处就脱离了 dict 结构——第一版 `password` 明文落盘。教训：脱敏必须挂在"值离开调用方的那一刻"。
- **迁移 ≠ initdb ≠ compose**：`docker/initdb/` 只在 pgdata 卷为空时执行一次（环境开荒：装扩展）；`migrations/` 跟应用版本走可重复执行（schema 演化）；compose 只声明拓扑不执行 SQL。业务表绝不能放 initdb——否则加表就得 `down -v` 清卷毁数据。
