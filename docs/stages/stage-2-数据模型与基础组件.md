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
| `migrations/001_init.sql` | `tenant`、`kb` 表 |
| `app/rag_registry.py` | 实例懒创建、复用、空闲淘汰、显式释放 |
| `app/llm_client.py` | 统一模型入口（埋点/并发/超时/重试） |

数据模型（最小）：

| 表 | 关键字段 | 说明 |
|---|---|---|
| `tenant` | `id`、`name`、`status`、`quota` | 客户；`status` 控制是否开通 |
| `kb` | `id`、`tenant_id`、`workspace`、`name` | 知识库；`workspace` 与引擎对接 |
| `user` | `id`、`tenant_id`、`role`、`password_hash` | 用户；`role` 供 RBAC 用 |

> 注意：文档原文、向量、图谱、状态**都在 LightRAG 自己的 PG 存储里**，不在你这几张业务表。业务表只放"客户/库/用户"这类元信息。

### 关键接口或页面
无 HTTP 接口。用一段临时脚本（`scripts/try_registry.py`）验证注册表行为即可。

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
