# KB-SaaS

**把散落的文档，变成会回答问题的知识库。**

把 PDF、Word、Markdown 笔记上传到你的专属知识库——KB-SaaS 自动解析并构建知识图谱，之后像聊天一样提问，答案实时流式输出、来源可追溯。你的 AI 助手（Claude Desktop、Cursor 等）也能通过 MCP 直接接入同一个知识库。

[English](./README.md) | 简体中文

![KB-SaaS 封面：把散落的知识，变成可问答的资产](./assets/screenshots/hero.png)

## 你可以用它做什么

### 1. 把文档组织进互相隔离的知识库

![知识库列表](./assets/screenshots/kb-list.png)

注册即获得私有的、按租户隔离的工作空间。想建多少个知识库都可以——一个项目一个、一个主题一个。每个库拥有独立隔离的解析管线与存储，并在创建时声明文档语言，保证抽取质量始终一致。

### 2. 上传一次，解析全自动

![文档管理](./assets/screenshots/documents.png)

拖入 Markdown、PDF、Word、Excel、PPT 或 TXT 文件（≤10MB）。解析自动进行：每个文件实时显示状态与进度，直到完整写入向量库与知识图谱。同名文件自动判重，重复上传不会产生隐藏副本。

### 3. 像聊天一样向知识库提问

![智能问答](./assets/screenshots/qa.png)

用自然语言提问，答案实时流式输出，并且只基于**你上传的文档**而非模型的想象。多轮会话按知识库保存，随时接着上次继续聊，重要的内容一键收藏为摘录。

### 4. 看见知识之间的连接

![知识图谱](./assets/screenshots/knowledge-graph.png)

每个知识库都会生长出一张可视化知识图谱。拖拽、缩放、点击任意实体，查看它的定义、来源文档与最相关的概念——这是一张"你的资料到底如何关联"的地图，而不只是一列文件。

### 5. 让 AI Agent 接入你的知识库

![开发者控制台](./assets/screenshots/developer-console.png)

知识库不只服务于人。生成带权限的 API Key（只读 / 读写），复制一段现成的 MCP 配置片段——粘贴进 Claude Desktop 或 Cursor，你的 AI 助手几秒钟内就能开始基于你的文档回答问题。

## 功能特性

| 模块 | 说明 |
|---|---|
| 多租户与认证 | 邮箱验证码注册、JWT 访问/刷新令牌、RBAC、注册即创建隐式租户，数据按租户隔离 |
| 知识库管理 | 建库、文档上传与解析状态跟踪、删除，支持 md/pdf/docx/xlsx/pptx/txt |
| 检索问答 | LightRAG 混合检索（向量 + 图谱 + 关键词），SSE 流式输出，引用溯源（citations） |
| 知识图谱 | 图谱数据查询与前端可视化 |
| 会话与摘录 | 多轮会话管理、摘录收藏 |
| 异步任务 | 文档入库、查询均支持异步 job（202 + 轮询），适配长耗时 LLM 调用 |
| 稳定性 | 统一错误码规范、限流（429 + Retry-After）、结构化日志与 requestId |
| Agent 接入 | 公开 `/openapi.json`、`/llms.txt`、`/robots.txt`、`/sitemap.xml`，MCP Server，PAT 鉴权 |
| WebMCP | 前端通过 `navigator.modelContext` 向访客 Agent 暴露只读站点信息 |
| CI | GitHub Actions 自动执行 Agent Readiness 审计 |

## 技术栈

| 层 | 选型 |
|---|---|
| 后端 | Python 3.13 · FastAPI · LightRAG（`lightrag-hku`，锁定 1.5.8） |
| 前端 | Vue 3 · TypeScript · Vite · Element Plus · Pinia |
| 数据库 | PostgreSQL 17 + pgvector（业务表 + 向量/图/KV 存储全部落 PG，单库架构） |
| 认证 | JWT（access + refresh）· RBAC · PAT（`kb_` 前缀，编程访问） |
| 模型 | OpenAI 兼容 API（LLM 与 Embedding 支持独立供应商配置，入库/关键词/回答可按角色拆分模型） |
| MCP | 官方 MCP Python SDK，Streamable HTTP，同进程挂载 `/mcp` |

## 架构

```mermaid
flowchart LR
    subgraph Client["客户端"]
        UI["Vue 3 Web 应用"]
        AG["AI Agent（MCP / HTTP 客户端）"]
    end
    subgraph Backend["FastAPI 后端"]
        API["REST API<br/>JWT + RBAC + PAT"]
        MCPS["MCP Server /mcp<br/>Streamable HTTP"]
        RAG["LightRAG 引擎"]
    end
    DB[("PostgreSQL 17 + pgvector<br/>业务表 + 向量 / 图 / KV")]
    LLM["LLM / Embedding 供应商<br/>OpenAI 兼容"]

    UI --> API
    AG --> API
    AG --> MCPS
    API --> RAG
    MCPS --> RAG
    RAG --> DB
    RAG --> LLM
```

## 快速开始

**前置条件**：Python 3.13+、Docker、Node.js 20+（前端包管理用 pnpm）、一个 OpenAI 兼容的 LLM API Key。

```bash
# 1. 启动数据库（PostgreSQL 17 + pgvector，宿主机端口 5433）
docker compose up -d

# 2. 配置环境变量（填入 LLM / Embedding / SMTP 等真实值）
cp env.example .env

# 3. 安装后端依赖（推荐 conda，venv 亦可）
conda create -n kb-saas python=3.13 -y && conda activate kb-saas
pip install -r requirements.txt

# 4. 前端依赖
cd src/web && pnpm install && cd ../..

# 5. 执行数据库迁移
python scripts/migrate.py

# 6. 启动服务
./scripts/dev.sh          # 一键后台启动前后端（日志见 logs/）
```

> `scripts/dev.sh` 默认使用 conda 环境 `kb-saas` 的 uvicorn；若环境路径不同，可手动启动：
>
> ```bash
> uvicorn app.main:app --app-dir src --reload   # 后端 :8000
> cd src/web && pnpm dev                        # 前端 :5173
> ```

**访问地址**

| 入口 | 地址 |
|---|---|
| Web 应用 | <http://localhost:5173> |
| 后端健康检查 | <http://localhost:8000/health> |
| Swagger 文档 | <http://localhost:8000/docs> |
| OpenAPI 规范 | <http://localhost:8000/openapi.json> |
| Agent 站点描述 | <http://localhost:8000/llms.txt> |
| MCP Server | <http://localhost:8000/mcp> |

## Agent 接入

系统支持两类凭证：人类用户走 JWT（Web 登录），程序/Agent 走 PAT（`kb_` 前缀个人访问令牌，登录后在开发者控制台生成，明文仅展示一次），均以 `Authorization: Bearer` 头传递。

**MCP 挂载**（以 Claude Desktop 为例）：

```json
{
  "mcpServers": {
    "kb-saas": {
      "url": "http://localhost:8000/mcp",
      "headers": { "Authorization": "Bearer kb_your_pat_here" }
    }
  }
}
```

**HTTP 调用**：

```bash
curl -H "Authorization: Bearer kb_your_pat_here" http://localhost:8000/kb
```

MCP Server 提供 4 个工具：`kb_list_kbs`（列出知识库）、`kb_list_documents`（列出文档）、`kb_query`（知识库问答，非流式）、`kb_upload_document`（上传文档入库，≤10MB）。

## 项目结构

```
├── AGENTS.md                # 面向 AI coding agent 的项目指南
├── assets/screenshots/      # README 截图
├── docker/                  # PG 初始化脚本（自动创建 vector 扩展）
├── migrations/              # SQL 迁移（顺序执行）
├── scripts/                 # dev.sh 一键启停 · migrate.py 迁移 · reset_accounts.sql
├── src/
│   ├── app/                 # FastAPI 后端（routers / services / repos / MCP）
│   └── web/                 # Vue 3 前端
├── tests/                   # 验证脚本（check_*.py）
├── docker-compose.yml       # 仅基础设施（pgvector:pg17）
└── env.example              # 环境变量模板（真实密钥不入库）
```

## Roadmap

- [x] 核心闭环：建库 → 上传 → 状态 → 流式问答 → 删除
- [x] 摘录收藏、回答配置体系
- [x] 知识图谱可视化、引用溯源
- [x] 邮箱化注册 / 找回密码
- [x] Agent Readiness：llms.txt / 错误码规范 / PAT / MCP / 异步 job
- [x] 多模型角色通道（入库抽取 / 关键词 / 回答分模型配置）
- [ ] Credits 计量计价体系（token 级计量 → 模型费率 → 账户扣减）
- [ ] 会员与支付体系、A2A 生态

## 给 AI Coding Agent

用 AI agent 参与开发本项目？请阅读 [AGENTS.md](./AGENTS.md)——环境与命令、硬约束、Agent 接入面一览。
