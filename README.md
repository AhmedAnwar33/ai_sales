# AI-First Application Platform (`ai_first_platform` v1.5)

A fast, **Python-First**, **Multi-Tenant**, **AI-Native Application Framework** built on **FastAPI + SQLAlchemy 2.0 + PostgreSQL 16 `FORCE RLS` + LangGraph + LiteLLM + MCP + HTMX/Tabler RTL**.

Designed for teams building **AI-First SaaS products**, **autonomous agent workflows**, or **high-speed AI Sidecar brains connected to Odoo 19** — without heavy SPA build steps or vendor lock-in.

## Key Capabilities (`v1.5.0`)

- **Zero-Trust Multi-Tenancy & Security:**
  - 3-Role PostgreSQL 16 model (`app_owner` / `app_user NOBYPASSRLS` / `app_admin`) with automated **CI RLS Coverage Guard**.
  - Argon2id passwords, HS256 JWT + Rotating Refresh Cookies (family revocation), Scoped API Keys, MultiFernet Secrets Vault.
  - Multi-Company Organization Switcher, PyCasbin per-org & per-user module permissions, and fine-grained **Record-Level Scope** (`RecordScopePolicy`).
- **Declarative Python UI Engine (Zero XML / Zero `npm` build):**
  - Clean HTML5 Path-Based URLs (`/app/<path>[/<id>|/new]`) powered by **Jinja2 + HTMX + Alpine.js + Tabler RTL/LTR** + Live Theme Customizer Drawer.
  - Typed Python `FormView`, `ListView`, and Drag & Drop Pipeline `KanbanView` (SortableJS + HTMX) with **15 built-in Widgets** and programmatic view inheritance (`insert_after`, `add_tab`, zero XPath).
  - Full Search Bar (**Filters + Group By + ★ Saved Favorites**), Hierarchical Collapsible **MenuRegistry**, and isolated Superadmin panel (`/admin`).
- **AI Engineering, Automation & Scheduling Core:**
  - **Event Automation Rules Engine:** binds any `DomainEvent` (e.g. Kanban stage change) to **LangGraph HITL Agents**, **Webhooks**, **Unified Chatter AI notes**, or chained events with millisecond telemetry.
  - **PostgreSQL `FOR UPDATE SKIP LOCKED` Scheduled Jobs:** durable Interval & 5-field Cron jobs per tenant — zero Redis/Celery required.
  - **Unified Chatter & Automatic Field Tracking** on any model.
  - **LangGraph (`AsyncPostgresSaver` in `langgraph_state`)** restart-resilient HITL approvals, **LiteLLM** structured Pydantic retries, **Hybrid `pgvector` HNSW + FTS RAG** with Pre-Retrieval Role ACL, and **MCPServer**.
- **Enterprise Utilities & Integrations:**
  - Atomic per-tenant **Smart Sequences** (`CNT/2026/0001`), **WeasyPrint RTL PDF** & HTML Email Generator, Odoo-style declarative ORM `fields.*` (`Many2one`, `One2many`, `Many2many`), `aifw` module scaffold CLI, and **Odoo 19** `/json/2` + XML-RPC connector.

## Quick Start

```bash
cp .env.example .env
python3 -m venv .venv
.venv/bin/pip install -e ".[ai,admin,dev]"
.venv/bin/aifw db-upgrade
make check
.venv/bin/uvicorn framework.web.app:create_app --factory --host 127.0.0.1 --port 8090
```

## Documentation & Architecture Maps

- **Official Developer Handbook:** [`DEVELOPER_GUIDE.md`](./DEVELOPER_GUIDE.md)
- **Verified Operations Runbook:** [`.sdm/RUNBOOK.md`](./.sdm/RUNBOOK.md)
- **Project Status & Evidence Report:** [`.sdm/STATUS_REPORT.md`](./.sdm/STATUS_REPORT.md)
- **Interactive Archify Diagrams:** [`.sdm/DIAGRAMS.md`](./.sdm/DIAGRAMS.md)
- **Cloud Lean Deployment ($10/mo GCP):** [`docs/GCP_LEAN_DEPLOY_RUNBOOK.md`](./docs/GCP_LEAN_DEPLOY_RUNBOOK.md)
- **Contributing & Security:** [`CONTRIBUTING.md`](./CONTRIBUTING.md) · [`SECURITY.md`](./SECURITY.md) · [`LICENSE`](./LICENSE)
