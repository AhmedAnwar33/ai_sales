# AI-First Application Platform (`ai_first_platform`)

Reusable, **Python-First**, Multi-Tenant AI Engineering Application Platform built on **Plan B (Composable FastAPI Core)**:
- **01. Application Experience:** Odoo 18+ Clean Path-Based URLs (`/app/<path>[/<id>|/new]`) via `Jinja2 + HTMX + Alpine.js + Tabler RTL/LTR` + `Starlette-Admin` (`/admin`) + Versioned REST/SSE API (`/api/v1/*`)
- **02. Platform Core:** `FastAPI`, `SQLAlchemy 2.0`, `Alembic`, `PostgreSQL 16 FORCE RLS` (3-role model), `PyCasbin`, `Babel` (`ar` RTL / `en` LTR), `Jinja2` Templates, `MultiFernet` Vault
- **03. Module Engine:** `pluggy` hooks, declarative `module.toml`, `ActionRegistry`, typed `EventBus`, per-module Alembic branches
- **04. AI Engineering Engine:** `Aegra` / `LangGraph` (durable `AsyncPostgresSaver` + pure `interrupt()` HITL gates), `LiteLLM` + `Pydantic v2`, `pgvector` Hybrid RAG + Pre-Retrieval ACL, `FastMCP`, `Langfuse`
- **05–06. Governance & Quality Gates:** `ruff` (`C901 <= 15`), `mypy`, `import-linter` (`0` dependency cycles), automated PostgreSQL RLS Coverage Guard, `.sdm/`, and **Archify**.

> Always check [`.sdm/STATUS_REPORT.md`](./.sdm/STATUS_REPORT.md), [`.sdm/TASKS.md`](./.sdm/TASKS.md), and [`.sdm/RUNBOOK.md`](./.sdm/RUNBOOK.md) for verified project status and run instructions.
