# System Runbook & Usage Guide / دليل تشغيل واستخدام النظام

- **Project:** `ai_first_platform`
- **Last Verified:** `2026-12-29T17:22:00Z` @ `fe7ee67` (`v0.5.0-phase4`)

---

## 1. Prerequisites
- **Python `3.12+`** (verified `3.12.3`)
- **PostgreSQL 16 + `pgvector`** (verified `16.16` on `127.0.0.1:5432`)
- **Docker** (verified `29.3.1` for Lean/Enterprise Compose)

## 2. Local Setup & Verification

`[VERIFIED @ fe7ee67 on 2026-12-29]`

```bash
cd /home/ahmed/projects/ai_first_platform
python3 -m venv .venv
.venv/bin/pip install -e ".[dev,admin,ai]"
```

## 3. Run All Quality Gates (Lint + Typecheck + Architecture Contracts + Tests)

`[VERIFIED @ fe7ee67 on 2026-12-29]`

```bash
cd /home/ahmed/projects/ai_first_platform
make check
```
Runs:
1. `.venv/bin/ruff check framework modules cli tests migrations` (`C901 <= 15`)
2. `.venv/bin/mypy framework modules cli` (`48` files)
3. `.venv/bin/lint-imports` (`3` architectural contracts, `0` cycles)
4. `.venv/bin/pytest -v` (`26` tests covering Phases 0..4: Auth/FORCE RLS/RBAC/Vault, Babel RTL/LTR & Odoo 18+ Dual-Mode `/app/*`, Isolated `/admin`, Module Engine + `contacts_demo` disable proof, Restart-Resilient LangGraph HITL, Hybrid RAG Pre-Retrieval ACL, and MCPServer)

## 4. AI Engineering Engine Endpoints (Phase 4 Verified)

- `POST /api/v1/ai/runs` (`agents:run`) — Launch a durable `LangGraph` workflow (pauses cleanly at pure `interrupt()` and persists state in PostgreSQL `langgraph_state`)
- `GET /api/v1/ai/runs`, `GET /api/v1/ai/runs/{thread_id}` (`agents:run`) — Inspect tenant-isolated runs (`FORCE RLS`)
- `POST /api/v1/ai/runs/{thread_id}/resume` (`hitl:approve`) — Approve or reject a paused run (survives full process restarts; enforces `FORCE RLS` + RBAC)
- `POST /api/v1/ai/rag/documents` (`agents:run`) — Ingest chunked `pgvector` documents with `allowed_roles`
- `POST /api/v1/ai/rag/search` (`agents:run`) — Hybrid `pgvector` Cosine + PostgreSQL FTS RRF search with Pre-Retrieval Role ACL
- `GET /api/v1/ai/mcp/tools` (`agents:run`) — Inspect `MCPServer` tools and `ToolSafetyClass`
- `GET /app/approvals` — Odoo 18+ RTL/LTR Human Approval Queue UI

## 5. Platform CLI (`aifw`) & Local Dev Server

```bash
# Scaffold a new isolated FORCE-RLS business module
.venv/bin/aifw new-module sales_crm --title-en "Sales CRM" --title-ar "المبيعات" --path sales

# Upgrade core + all enabled module Alembic branches
.venv/bin/aifw db-upgrade

# Start local dev server [UNVERIFIED — app verified via httpx ASGITransport]
.venv/bin/uvicorn framework.web.app:create_app --factory --host 127.0.0.1 --port 8090 --reload
```
