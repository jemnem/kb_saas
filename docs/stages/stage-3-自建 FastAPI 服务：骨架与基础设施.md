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
