# Stage 3 — 自建 FastAPI 服务：骨架与基础设施

> 本文拆自《[从0搭建SaaS系统-学习与搭建路径.md](../从0搭建SaaS系统-学习与搭建路径.md)》。全局技术选型基线、九阶段路线图与协作方式见主文档；上一阶段未过关不要进入本阶段。

### 阶段目标
搭出服务的"骨架和免疫系统"：应用工厂、中间件顺序、全局错误处理、输入校验、健康检查、CORS、优雅停机。这一阶段**还没有业务接口**，但它决定了后面所有接口的质量下限。

### 前置知识
- FastAPI 的依赖注入（`Depends`）、中间件、 lifespan 的基本概念。
- HTTP 状态码语义：400/401/403/404/409/422/429/500 分别在什么场景用。

### 🔧 具体任务
1. **应用工厂**：写 `create_app()`，把配置、中间件、路由、异常处理器集中装配；启动/关闭用 lifespan。
2. **中间件顺序**：requestId → 结构化日志 → 错误处理 → CORS（显式来源，不用通配符）。
3. **全局错误处理**：捕获类型化异常，返回统一结构 `{"code", "message", "requestId"}`；**绝不返回堆栈或内部细节**。
4. **输入校验**：所有入参用 Pydantic 模型在边界校验，不信任客户端数据。
5. **健康检查**：`/health`（活着）+ `/ready`（就绪：DB 连通、实例可用才接流量）。
6. **优雅停机**：lifespan 关闭时，摘流量 → 排空在途请求 → 释放所有实例。

错误处理骨架：

```python
class ApiError(Exception):
    code: str
    status: int

@app.exception_handler(ApiError)
async def handle_api_error(request, exc):
    return JSONResponse(
        status_code=exc.status,
        content={"code": exc.code, "message": exc.message, "requestId": get_request_id()},
    )
```

### 需要实现的文件或模块
| 文件 | 职责 |
|---|---|
| `app/main.py` | `create_app()` 应用工厂 |
| `app/middleware/__init__.py` | requestId、日志、错误处理、CORS 的注册 |
| `app/errors.py` | 异常处理器的挂接（沿用 Stage 2 的错误体系） |
| `app/routers/health.py` | `/health`、`/ready` |
| `app/deps.py` | 公共依赖（如取 requestId、取 registry） |

### 关键接口或页面
| 方法 | 路径 | 返回 |
|---|---|---|
| GET | `/health` | `{"status":"ok"}` |
| GET | `/ready` | 就绪 200，未就绪 503 |

### ✅ 验证方式
- `curl /health` 返回 200；把 PG 停掉，`curl /ready` 返回 503。
- 故意访问一个不存在的路由，返回统一 404 结构，没有堆栈。
- 发一个缺字段的请求，返回 422 且错误结构统一。
- `Ctrl+C` 停机时日志显示"排空完成、实例已释放"，没有残留连接。

### 常见坑
- **控制器里写业务逻辑**：路由函数只做"解析请求→调服务→格式化响应"，规则放服务层。
- **返回原始异常堆栈**：既泄露内部信息，又让前端无法统一处理。
- **CORS 用 `*`**：生产必须显式来源。
- **lifespan 里忘了释放实例**：和 Stage 2 的坑连着，停机也必须走 `finalize_storages()`。

### 📖 学习重点
能画清中间件顺序、能说清"为什么错误要规范化、为什么要 `/ready` 而不只是 `/health`"。这两个是上线时最容易被安全评审问到的点。

## 实现记录（2026-12-08，已全部实现并验收通过，commit cd971b6）

本节是各任务落地时的设计决策与踩坑记录，供日后追溯。

### 各任务的设计决策与理由

| 任务 | 关键决策 | 为什么 |
|---|---|---|
| ① 应用工厂 | `create_app()` 是唯一装配点，路由模块禁止自己 `import app` 挂东西 | 装配点唯一才能一眼看清服务装了什么；工厂是函数不是全局变量，测试可造独立实例、多 worker 互不串 |
| ① 应用工厂 | 资源挂 `app.state`，路由经 deps 取，不用模块级全局变量 | 全局变量在测试/多进程下无法隔离替换；挂 state 后 `dependency_overrides` 一行换 mock |
| ① 应用工厂 | 生产环境关闭 `/docs`（`docs_url=None if app_env=="prod"`） | 接口文档是攻击面情报来源，生产不暴露 |
| ① lifespan | 启动顺序 日志→连接池→注册表→淘汰任务，关闭严格逆序 | 依赖关系决定顺序：注册表建实例要写库（池先就位）；释放反向拆——先停淘汰任务（防 close 瞬间又 get 新实例），再 finalize 实例，最后关池。"谁后建、谁先拆" |
| ① lifespan | uvicorn 与 lifespan 分工：SIGTERM → uvicorn 停止接新连接并排空在途请求 → 才进 lifespan 关闭段 | lifespan 关闭段跑在排空完成之后，只管释放资源，不会看到请求 |
| ② 中间件 | 纯 ASGI 写法（手写 `__call__`），不用 BaseHTTPMiddleware | BaseHTTPMiddleware 每请求另起任务，contextvar 跨任务传递有历史微妙 bug；纯 ASGI 同协程执行，行为可预期开销小 |
| ② 中间件 | requestId 尊重网关透传的 `x-request-id`，没有才生成 | 分布式部署全链路必须共用一个 ID 才能串起来 |
| ② 中间件 | requestId 回写响应头并 `expose_headers` | 客户端报障时带上它，grep 日志即可还原现场 |
| ② 中间件 | 访问日志只记 method/path/status/耗时，不记请求体 | 请求体是用户数据（prompt/文档原文），进日志违反 Stage 2 脱敏规则 |
| ② 中间件 | 访问日志分级：2xx/3xx=info，4xx=warning，5xx=error | 报警系统按级别过滤即可，不用自己写解析 |
| ③ 错误处理 | 用 `@app.exception_handler` 而非 try/except 或中间件统一 catch | 异常处理器按类型继承链就近匹配、注册一次全局生效；路由函数只管 `raise AppError`，延续 Stage 2"服务层抛是什么错、HTTP 层决定怎么回"的分工 |
| ③ 错误处理 | 兜底 500 响应固定文案，堆栈只进日志 `logger.exception()` | 攻击者故意发畸形请求就是在等报错里露出 SQL/路径/库名；`requestId` 进响应让客户端报障可定位 |
| ③ 错误处理 | 422 的 `errors()` 只保留 loc/msg，input（客户端原始值）丢弃 | input 里会带用户提交的原始数据（如 password），原样返回即泄露 |
| ③ 错误处理 | `AppError` 日志记 warning 而非 error | 业务异常是预期内错误，不是事故；error 级留给真正未预期的异常 |
| ④ 健康检查 | `/health` 不碰任何资源；`/ready` 才查 DB+注册表 | 两个探针回答两个决策者的问题：容器探活（失败→重启进程） vs 负载均衡（失败→摘流量不重启）；/health 混入依赖检查就失去了"进程活着"的独立信号 |
| ④ 健康检查 | /ready 探针自身 try/except 兜底，失败记 warning 后 503 | 探针抛 500 会被探活系统误判为"进程崩了"触发错误的重启动作 |
| ④ 健康检查 | 探针不做鉴权、响应带逐项 `checks` 明细 | 基础设施调用不能要求登录态；checks 明细让运维一眼定位哪个组件挂了 |
| ⑤ deps | `get_registry` 缺失抛 RuntimeError 而非 AppError | lifespan 保证路由可用时注册表必在，缺失是编程错误（lifespan 没跑），用裸异常炸出来区别于业务异常 |

### 中间件运行顺序（自绘锚点）

```
HTTP 请求 → CORS（最外层：预检 OPTIONS 在此短路）
         → requestId 中间件（透传/生成 → contextvar → 回写响应头）
         → 访问日志中间件（method/path/status/耗时）
         → 业务路由 + 全局异常处理器（raise AppError → 统一 JSON）
响应按相反顺序穿出（洋葱模型）
```

关键规则：**`add_middleware` 后写的在最外层**，所以代码里先日志后 CORS，运行时 CORS 最先接触请求。CORS 必须最外——它要在预检请求碰到任何业务逻辑前短路回答。

### 验收结果（全部通过）

| 场景 | 验证的设计承诺 | 结果 |
|---|---|---|
| GET /health | 探活不碰资源 | 200 `{"status":"ok","env":"dev"}` |
| GET /ready（PG 正常） | 就绪探针全绿 | 200，`checks.db/registry=true` |
| GET /ready（**真停 PG**） | 探针失败不抛 500 | 503 + `checks.db=false` + WARNING 日志 |
| 访问不存在路由 | 404 统一结构无堆栈 | `{"code":"NOT_FOUND","message":"资源不存在","requestId":...}` |
| 缺字段 POST（TestClient 临时脚本） | 422 统一结构 + input 脱敏 | `VALIDATION_ERROR` + 字段级 details |
| 路由 raise 带机密的异常 | 兜底 500 不回显内部细节 | 响应固定文案，堆栈只在日志 |
| SIGTERM 停机 | 摘流量→排空→逆序释放 | 日志链 `Shutting down → 开始停机 → 注册表已清空 → 连接池已关闭 → 排空完成、实例已释放` |
| CORS 预检 | 显式来源白名单 | 允许来源 200 / 白名单外 400 |
| requestId | 日志+响应头+错误响应三处同 ID | 实测回显一致 |

方法论：handler 逻辑用 TestClient 临时脚本验（Stage 3 尚无 POST 路由，不为验收污染代码库）；链路行为走真实 uvicorn；破坏性场景（停 PG、发 SIGTERM）真做不 mock。

### 实际踩过的坑

- **uvicorn.access 访问日志重复**：configure_logging 收敛 uvicorn handler 后其日志仍 propagate 到根，一条请求打两遍（uvicorn.access + app.access）。修复：`uvicorn.access.propagate = False`，访问观测只看自研的 app.access。
- **404 文案优先级反了**：`exc.detail if exc.detail else 中文映射` 中 Starlette 默认 detail="Not Found" 非空，中文映射永远轮不到。修复：中文映射优先，detail 只做兜底。
- **`@asynccontextmanager` 返回标注废弃**：`AsyncIterator[None]` → `AsyncGenerator[None]`（3.13 起 SendType 默认 None）；对象实际是 AsyncGenerator，标 AsyncIterator 是"降格标注"。
- **端口 8000 被其他项目占用**：my_qdrant 项目服务占 8000，多项目共机要有端口规划意识；`dev.sh` 的 nohup 进程在 agent 沙箱内会被回收，验证期用工具托管的后台 uvicorn。
- **5433 是 SSH 隧道转发远程 PG**：停本地容器 ≠ 停数据库，第一次验 /ready 503 时远程 PG 仍活、探针照样 200。"DB 不可用"类场景必须停真正的 PG。
