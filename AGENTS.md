# AGENTS.md

Quick reference and hard constraints for AI coding agents. For human-facing docs, see [README.md](./README.md) (English) or [README.zh-CN.md](./README.zh-CN.md) (Chinese).

## Project Overview

Multi-tenant RAG knowledge-base SaaS:

- **Backend**: FastAPI + LightRAG (`lightrag-hku==1.5.8`, pinned — import and call only, never modify)
- **Frontend**: Vue 3 + TypeScript + Vite + Element Plus + Pinia (`src/web/`)
- **Database**: a single PostgreSQL 17 + pgvector instance carries everything (business tables + LightRAG vector/graph/KV tables), host port **5433**
- **Layering**: `src/app/routers` (HTTP boundary, validation only) → `services` (business logic) → `repos` (SQL); controllers hold no business logic, services never touch HTTP types, and every repo query filters by `tenant_id`

## Environment & Common Commands

| Purpose | Command |
|---|---|
| Python | conda env `kb-saas` (Python 3.13, `/Users/jeminem/miniconda3/envs/kb-saas/bin/python`) |
| Start/stop both apps | `./scripts/dev.sh` (start/stop/restart/status; background, logs in `logs/`) |
| Backend manually | `uvicorn app.main:app --app-dir src --reload` (port 8000) |
| Frontend manually | `cd src/web && pnpm dev` (port 5173) |
| Database | `docker compose up -d` (pgvector:pg17); **port 5432 is taken, always use 5433** |
| Migrations | `python scripts/migrate.py` (idempotent, tracked in `schema_migrations`) |
| Tests | `tests/check_*.py` are manual verification scripts (intentionally excluded from pytest); pytest collects `tests/unit` and `tests/integration` only |
| Frontend type check | `cd src/web && pnpm build` (vue-tsc) |

## Hard Constraints (violating these breaks things)

1. **LightRAG is a pinned dependency**: import it, create instances, call its API — never patch engine source.
2. **Never set `POSTGRES_WORKSPACE`**: it is a remapping override that breaks workspace isolation (guarded by `config.py` FORBIDDEN_KEYS + registry checks).
3. **EmbeddingFunc must return a 2D numpy array**; rag_registry wraps clients with module-level functions + `functools.partial` (bound methods get deep-copied together with the registry by `_build_global_config`, and the registry holds asyncio.Tasks, which are not picklable).
4. **The embedding model must stay consistent for the entire lifetime**: switching models makes old workspaces refuse to start (`EmbeddingBaselineMismatchError`); recovery requires SQL-level cleanup or dropping the DB.
5. **Engine PG tables are lowercase**: match with `ILIKE 'lightrag%'` in `information_schema`; never quote identifiers in direct SQL.
6. **OpenAI SDK clients must pass `max_retries=0`**: the SDK's built-in retries stack with the unified `llm_client` retry policy (up to 9 attempts).
7. **Auth first, routing after**: never accept a client-supplied `workspace` parameter to pick a namespace; isolation is enforced server-side.
8. **Document upload is idempotent**: `doc_id = mdhash(filename)`; any same-name record (regardless of status) counts as a duplicate; retry after failure = delete then re-upload.
9. **Extraction language is a KB-level property** (`kb.language`, chosen at creation, immutable afterwards): language must stay uniform for a KB's whole lifetime; cross-language extraction never merges concepts.
10. **Schema changes only via new migration files**: `migrations/NNN_*.sql` run in order with a ledger table; **never edit an applied migration**.
11. **Configuration is env-var driven**: commit `env.example` only; never commit `.env`, real secrets, or tokens into code/logs/git.

## API Conventions

- Unified error structure + global handlers (`src/app/errors.py`); clients always receive normalized JSON, never stack traces.
- Rate-limit responses (429) must include `Retry-After` + `RateLimit-*` headers; the polling endpoint `GET /queries/{job_id}` has its own limit (`RATE_LIMIT_POLL_PER_MINUTE`).
- Async job pattern: submit returns `202` + poll endpoint, tuned for long-running LLM calls.

## Agent-Facing Surface (keep these in sync)

These are external contracts; any change must keep the implementation and the READMEs in sync:

- `/openapi.json` is public, with `securitySchemes` declaring JWT and PAT (`kb_`-prefixed, `Authorization: Bearer`) credentials.
- Static discovery layer: `/llms.txt`, `/robots.txt`, `/sitemap.xml` (`src/app/routers/discovery.py`) — must be registered before any catch-all route.
- MCP server mounted in-process at `/mcp` (Streamable HTTP, stateless) with tools: `kb_list_kbs`, `kb_list_documents`, `kb_query`, `kb_upload_document` (`src/app/mcp_server.py`).

## Docs Conventions

- `docs/` is gitignored (internal documents stay out of GitHub).
- READMEs cross-link via **file-relative links**: `README.md` (English, primary) ⇄ `README.zh-CN.md` (Chinese) — no in-page anchors.
- Stage implementation records, pitfalls, and design decisions live in `docs/` (local); significant issues are tracked in `docs/待解决问题.md`.
