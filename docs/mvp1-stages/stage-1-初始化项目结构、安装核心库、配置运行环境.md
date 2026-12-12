# Stage 1 — 初始化项目结构、安装核心库、配置运行环境

> 本文拆自《[从0搭建SaaS系统-学习与搭建路径.md](../从0搭建SaaS系统-学习与搭建路径.md)》。全局技术选型基线、九阶段路线图与协作方式见主文档；上一阶段未过关不要进入本阶段。

### 阶段目标
建一个能跑起来的空工程：依赖装对、环境变量集中管理、PostgreSQL 起得来、向量扩展能建、健康检查能返回。

### 前置知识
- conda 环境管理：本项目用 **conda env `kb-saas`**（Python 3.13.18），不用 venv。这是对主文档基线（venv + pip）的正式推翻：所有 python/pip 命令都用绝对路径 `/Users/jeminem/miniconda3/envs/kb-saas/bin/`。
- 知道容器（`docker`）是把数据库跑起来的最省事方式。

### 🔧 具体任务
1. 新建独立工程目录（`kb-saas/`，**不要**在 LightRAG 仓库里改），用 conda 建环境：`conda create -n kb-saas python=3.13`。
2. 装依赖：**只装 core，绝不装 `[api]` 附加组**；可选件逐个写进 `requirements.txt` 并锁版本，装完 `pip freeze` 生成 `requirements.lock.txt`。
3. 写 `.env.example`（只有占位值）和 `src/app/config.py`（启动时集中读取并校验，缺关键项就报错退出）。
4. 用 `docker-compose` 起 PostgreSQL（**不含 Redis**，MVP 暂不需要），确认能连、`vector` 扩展自动建好。
5. 写一个最小的 `/health` 接口和后台启动脚本，证明服务活着。

依赖安装（已定稿，见 `requirements.txt`）：

```bash
pip install lightrag-hku==1.5.8               # 核心，必须；锁定的稳定版
pip install "openai>=2.0.0,<4.0.0"            # 模型客户端（统一模型入口要用）
pip install "asyncpg>=0.31.0,<1.0.0" "pgvector>=0.4.2,<1.0.0"   # PG 存储
pip install "pypdf>=6.1.0" "python-docx>=0.8.11,<2.0.0" \
            "openpyxl>=3.0.0,<4.0.0" "python-pptx>=0.6.21,<2.0.0"  # 文档解析
pip install "fastapi>=0.115.0,<1.0.0" "uvicorn>=0.32.0,<1.0.0" \
            "python-multipart>=0.0.12" "python-dotenv>=1.0.0,<2.0.0"  # 自建服务
```

### 需要实现的文件或模块
| 文件 | 职责 | 状态 |
|---|---|---|
| `requirements.txt` | 依赖清单（范围约束 + 注释说明为什么装） | ✅ |
| `requirements.lock.txt` | `pip freeze` 生成的精确锁文件，CI/镜像按 lock 装 | ✅ |
| `.env.example` | 环境变量占位模板，真实 `.env` 进 `.gitignore` | ✅ |
| `src/app/config.py` | 集中读取环境变量、启动时校验、快速失败；禁止 `POSTGRES_WORKSPACE` | ✅ |
| `src/app/main.py` | 应用工厂 + 最小 `GET /health` | ✅ |
| `docker-compose.yml` | 起 PostgreSQL（pgvector/pgvector:pg17），宿主机端口 **5433** | ✅ |
| `docker/initdb/01-extensions.sql` | 挂载到 `/docker-entrypoint-initdb.d/`，首次初始化自动建 vector 扩展 | ✅ |
| `scripts/dev.sh` | 后台启动/停止/状态/帮助（start / stop / status / help） | ✅ |
| `.gitignore` | `.env`、`.venv/`、`logs/` 等不入库 | ✅ |

项目目录骨架（代码在 **`src/`** 下，这是对原方案的调整；后面阶段往里填）：

```
kb-saas/
├── src/
│   └── app/
│       ├── main.py            # 应用入口（create_app() 工厂 + /health）
│       ├── config.py          # 配置（BASE_DIR = config.py 所在路径上两级）
│       ├── errors.py          # 错误体系（Stage 2）
│       ├── logging.py         # 日志（Stage 2）
│       ├── database.py        # 连接池与迁移（Stage 2）
│       ├── rag_registry.py    # 实例注册表（Stage 2）
│       ├── llm_client.py      # 统一模型入口（Stage 2）
│       ├── deps.py            # 公共依赖（Stage 3 起）
│       ├── middleware/        # 中间件（Stage 3）
│       ├── auth/              # 认证（Stage 4）
│       ├── routers/           # 路由（Stage 3 起）
│       ├── services/          # 业务逻辑（Stage 5）
│       └── repos/             # 数据访问（Stage 5）
├── docker/initdb/             # PG 首次初始化脚本
├── scripts/dev.sh             # 后台启动脚本
├── tests/                     # 测试（Stage 6）
├── web/                       # 前端（Stage 7）
├── docs/                      # 文档（含 stages/ 各阶段施工图）
├── migrations/                # 数据库迁移（Stage 2）
├── .env.example
├── docker-compose.yml
├── requirements.txt
└── requirements.lock.txt
```

### 关键接口或页面
- `GET /health` → `{"status":"ok","env":"dev"}`，进程活着即返回。
- `GET /docs` → FastAPI 自带的接口文档页（自动生成）。

### 运行方式（Stage 1 实际落地）

```bash
# 数据库（后台常驻）
docker compose up -d

# 应用（后台运行，日志在 logs/dev.log）
./scripts/dev.sh start          # 启动；--no-reload 关闭自动重启
./scripts/dev.sh status         # 状态 + 最近日志
./scripts/dev.sh stop           # 停止
```

### ✅ 验证方式
- `docker compose up -d` 后能连上 PG；查询 `SELECT extname, extversion FROM pg_extension;`（连接 `-U kb -d kb_saas`）能看到 `vector`。
- 故意删掉 `.env` 里的 `DATABASE_URL` 再启动，程序**立刻报错退出**（`ConfigError: 缺少必需环境变量`），而不是跑到一半才崩。
- `curl http://localhost:8000/health` 返回 200 `{"status":"ok","env":"dev"}`。
- 确认**没有**设置 `POSTGRES_WORKSPACE` 环境变量——config.py 检测到它会直接拒绝启动（这条后面会救你一命）。

### 常见坑
- **装了 `[api]` 附加组**：会把自带 FastAPI、JWT、一堆用不到的驱动拖进来，和你自己的服务打架。只装 core + 逐个挑可选件。
- **运行时自动补装破坏锁版本**：库内部检测到缺包会自己装一个版本不受控的。所以可选件必须显式写进 `requirements.txt`。
- **图存储踩 Apache AGE**：默认的图后端依赖 AGE，托管库装不了。用 `PGTableGraphStorage`。
- **本地磁盘存数据**：数据一律进 PG，容器重启才不丢；这也是"本地部署和云上同形态"的前提。
- **端口冲突**：5432 已被其他项目的 PG 容器占用，kb-saas 用宿主机 **5433**。所有连接串（`.env` 的 `DATABASE_URL`、psql 调试）都用 5433。
- **initdb 脚本只跑一次**：`/docker-entrypoint-initdb.d/` 里的脚本只在 pgdata 卷**第一次初始化**时执行；`down -v` 删卷后才会重跑。所以它适合放 `CREATE EXTENSION`，**不适合放业务表**（业务表走 Stage 2 的迁移脚本，随代码演进）。
- **挂起的进程占着端口不放行**：如果用 Ctrl+Z 把 uvicorn 挂起（进程状态 T），端口既不监听也不释放，浏览器表现为 `ERR_CONNECTION_TIMED_OUT`。用 `./scripts/dev.sh stop` 或先 `fg` 再退出。
- **config 的 BASE_DIR 容易少算层级**：`config.py` 在 `src/app/` 下，项目根目录是它所在路径的**上两级**（`parents[2]`）。算错一层会加载到不存在的 `src/.env`，报"缺少必需环境变量"。

### 📖 学习重点
能说清"core 和 `[api]` 组的区别""为什么可选件要手动装""为什么数据全落 PG、不用文件型后端""为什么扩展创建放 initdb 而建表要走迁移"。这四条是后面所有存储与隔离设计的基础。

### 实施状态（2026-12-07）
Stage 1 已全部完成并通过验证：依赖锁定 `lightrag-hku==1.5.8`（conda env `kb-saas`，Python 3.13.18）、PG 容器正常、vector 扩展 0.8.7 已建、config 快速失败三项测试通过、`/health` 与 `/docs` 返回正常。可以进入 Stage 2。
