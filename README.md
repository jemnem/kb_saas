# KB-SaaS

**Turn scattered documents into a knowledge base that answers questions.**

Upload your PDFs, Word files, or Markdown notes to a private knowledge base — KB-SaaS parses them into a knowledge graph, then answers your questions with streaming responses and traceable sources. Your AI agents (Claude Desktop, Cursor, …) can plug into the same knowledge base via MCP.

English | [简体中文](./README.zh-CN.md)

![KB-SaaS landing page](./assets/screenshots/hero.png)

## What you can do

### 1. Organize documents into isolated knowledge bases

![Knowledge base list](./assets/screenshots/kb-list.png)

Every signup gets a private, tenant-isolated workspace. Create as many knowledge bases as you like — one per project or topic. Each one runs its own extraction pipeline with fully isolated storage, and declares its document language at creation so extraction quality stays consistent.

### 2. Upload once — parsing is automatic

![Document management](./assets/screenshots/documents.png)

Drop in Markdown, PDF, Word, Excel, PPT or TXT files (up to 10 MB). Parsing runs on its own: each file shows its status and progress until it is fully indexed into the vector store and the knowledge graph. Same-name uploads are deduplicated, so re-uploading never creates hidden duplicates.

### 3. Chat with your knowledge

![Streaming Q&A](./assets/screenshots/qa.png)

Ask questions in plain language. Answers stream in real time, grounded in *your* documents rather than the model's imagination. Multi-turn sessions are kept per knowledge base, so you can pick up a discussion where you left off, and collect excerpts worth keeping.

### 4. See how your knowledge connects

![Knowledge graph](./assets/screenshots/knowledge-graph.png)

Every knowledge base grows a living knowledge graph. Drag, zoom, and click any entity to see its definition, which documents it came from, and its most related concepts — a map of how your material actually connects, not just a list of files.

### 5. Plug in your AI agents

![Developer console](./assets/screenshots/developer-console.png)

Your knowledge base isn't just for humans. Generate scoped API keys (read-only or read-write) and copy a ready-made MCP config snippet — paste it into Claude Desktop or Cursor, and your AI assistant starts answering from your documents in seconds.

## Features

| Module | Description |
|---|---|
| Multi-tenancy & Auth | Email verification code registration, JWT access/refresh tokens, RBAC, implicit tenant per signup, tenant-isolated data |
| Knowledge Base | Create KBs, upload & parse documents with status tracking, deletion; supports md/pdf/docx/xlsx/pptx/txt |
| Retrieval & Q&A | LightRAG hybrid retrieval (vector + graph + keyword), SSE streaming output, citation tracing |
| Knowledge Graph | Graph data query with frontend visualization |
| Sessions & Excerpts | Multi-turn conversation management, excerpt collection |
| Async Jobs | Ingestion and queries run as async jobs (202 + polling), suited for long-running LLM calls |
| Reliability | Standardized error codes, rate limiting (429 + Retry-After), structured logs with requestId |
| Agent Integration | Public `/openapi.json`, `/llms.txt`, `/robots.txt`, `/sitemap.xml`, MCP Server, PAT auth |
| WebMCP | Frontend exposes read-only site info to visiting agents via `navigator.modelContext` |
| CI | GitHub Actions pipeline running an Agent Readiness audit |

## Tech Stack

| Layer | Choice |
|---|---|
| Backend | Python 3.13 · FastAPI · LightRAG (`lightrag-hku`, pinned 1.5.8) |
| Frontend | Vue 3 · TypeScript · Vite · Element Plus · Pinia |
| Database | PostgreSQL 17 + pgvector (business tables + vector/graph/KV all in a single PG database) |
| Auth | JWT (access + refresh) · RBAC · PAT (`kb_`-prefixed tokens for programmatic access) |
| Models | OpenAI-compatible APIs (LLM and Embedding may use separate providers; extraction/keyword/answer can use per-role models) |
| MCP | Official MCP Python SDK, Streamable HTTP, mounted in-process at `/mcp` |

## Architecture

```mermaid
flowchart LR
    subgraph Client["Clients"]
        UI["Vue 3 Web App"]
        AG["AI Agents (MCP / HTTP)"]
    end
    subgraph Backend["FastAPI Backend"]
        API["REST API<br/>JWT + RBAC + PAT"]
        MCPS["MCP Server /mcp<br/>Streamable HTTP"]
        RAG["LightRAG Engine"]
    end
    DB[("PostgreSQL 17 + pgvector<br/>Business + Vector / Graph / KV")]
    LLM["LLM / Embedding Providers<br/>OpenAI-compatible"]

    UI --> API
    AG --> API
    AG --> MCPS
    API --> RAG
    MCPS --> RAG
    RAG --> DB
    RAG --> LLM
```

## Quick Start

**Prerequisites**: Python 3.13+, Docker, Node.js 20+ (pnpm for the frontend), and an OpenAI-compatible LLM API key.

```bash
# 1. Start the database (PostgreSQL 17 + pgvector on host port 5433)
docker compose up -d

# 2. Configure environment variables (fill in LLM / Embedding / SMTP values)
cp env.example .env

# 3. Install backend dependencies (conda recommended, venv works too)
conda create -n kb-saas python=3.13 -y && conda activate kb-saas
pip install -r requirements.txt

# 4. Frontend dependencies
cd src/web && pnpm install && cd ../..

# 5. Run database migrations
python scripts/migrate.py

# 6. Start the services
./scripts/dev.sh          # one-click background start for backend + frontend (logs in logs/)
```

> `scripts/dev.sh` expects the uvicorn binary from the conda env `kb-saas`. If your paths differ, start manually:
>
> ```bash
> uvicorn app.main:app --app-dir src --reload   # backend :8000
> cd src/web && pnpm dev                        # frontend :5173
> ```

**Endpoints**

| Entry | URL |
|---|---|
| Web app | <http://localhost:5173> |
| Backend health check | <http://localhost:8000/health> |
| Swagger UI | <http://localhost:8000/docs> |
| OpenAPI spec | <http://localhost:8000/openapi.json> |
| Agent site description | <http://localhost:8000/llms.txt> |
| MCP Server | <http://localhost:8000/mcp> |

## Agent Integration

Two credential types are supported: human users authenticate with JWT (web login), while programs and agents use PATs (`kb_`-prefixed personal access tokens, created in the developer console, plaintext shown only once). Both are passed via the `Authorization: Bearer` header.

**MCP mounting** (Claude Desktop example):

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

**HTTP calls**:

```bash
curl -H "Authorization: Bearer kb_your_pat_here" http://localhost:8000/kb
```

The MCP Server exposes 4 tools: `kb_list_kbs` (list knowledge bases), `kb_list_documents` (list documents), `kb_query` (non-streaming KB Q&A), and `kb_upload_document` (upload a document for ingestion, up to 10MB).

## Project Structure

```
├── AGENTS.md                # guide for AI coding agents
├── assets/screenshots/      # README screenshots
├── docker/                  # PG init scripts (auto-creates the vector extension)
├── migrations/              # SQL migrations (sequential)
├── scripts/                 # dev.sh start/stop · migrate.py · reset_accounts.sql
├── src/
│   ├── app/                 # FastAPI backend (routers / services / repos / MCP)
│   └── web/                 # Vue 3 frontend
├── tests/                   # verification scripts (check_*.py)
├── docker-compose.yml       # infrastructure only (pgvector:pg17)
└── env.example              # env template (real secrets never committed)
```

## Roadmap

- [x] Core loop: create KB → upload → status → streaming Q&A → delete
- [x] Excerpt collection, answer configuration system
- [x] Knowledge graph visualization, citation tracing
- [x] Email-based registration / password recovery
- [x] Agent Readiness: llms.txt / error-code spec / PAT / MCP / async jobs
- [x] Per-role model channels (extraction / keyword / answer)
- [ ] Credits metering & pricing (token-level metering → model rates → account deduction)
- [ ] Membership & payments, A2A ecosystem

## For AI Coding Agents

Working on this codebase with an AI agent? See [AGENTS.md](./AGENTS.md) — environment commands, hard constraints, and the agent-facing API surface.
