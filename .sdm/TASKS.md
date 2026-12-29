# Task Execution Ledger / سجل متابعة المهام

- **Project:** `ai_first_platform`
- **Last Updated:** `2026-12-29T14:09:00Z`

> **SDM Phase Gate Rule:** No Phase `N+1` code begins until Phase `N` passes
> `make check` (`ruff` + `mypy` + `lint-imports` + `pytest` + RLS Guard) and is
> tagged in Git.

## Active & Backlog Phases

| ID | Priority | Status | Task | Scope / Files | Acceptance Gate |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `PHASE-1` | `P0` | `BACKLOG` | Implement Auth (`Argon2id`, JWT + Refresh Cookies, Scoped API Keys), `PyCasbin` domain RBAC, `MultiFernet` Vault, and 3-Role PG16 `FORCE RLS` migration (`0002`) | `framework/security/`, `migrations/core/versions/0002_*.py`, `tests/` | `make check` passes + cross-tenant RLS, IDOR `403`, RBAC `403`, and CI RLS Guard tests pass |
| `PHASE-2` | `P0` | `BACKLOG` | Implement `Babel` i18n (`ar` RTL / `en` LTR), `Jinja2` Template Engine (UI + Prompts + Emails), Odoo 18+ `/app/<path>[/<id>\|/new]` Dual-Mode SSR/HTMX Router (`Vary: HX-Request, Accept-Language`, `?next=`, OOB, Catch-all Fallback), and `/admin` `Starlette-Admin` | `framework/i18n/`, `framework/templates/`, `framework/web/`, `themes/tabler_rtl/` | `make check` passes + SSR `F5` vs `HX-Request` Partial, `Vary` header, `ar ↔ en`, and `/app/*` Fallback tests pass |
| `PHASE-3` | `P1` | `BACKLOG` | Implement `ModuleLoader` (`module.toml` + `pluggy` hooks + per-module Alembic branches), `modules/contacts_demo`, and `Copier` scaffold CLI | `framework/kernel/`, `modules/contacts_demo/`, `cli/` | Disabling/deleting `contacts_demo` leaves core passing `make check` with `0` errors |
| `PHASE-4` | `P1` | `BACKLOG` | Implement AI Engine (`Aegra` / `LangGraph` + `AsyncPostgresSaver` + pure `interrupt()` gate + `agent_runs` RLS + `LiteLLM` + Hybrid RAG Pre-Retrieval ACL + `FastMCP` + `Langfuse`) | `framework/ai/`, `tests/` | Restart-resilient HITL test + cross-tenant `thread_id` isolation test + RAG ACL test pass |
| `PHASE-5` | `P2` | `BACKLOG` | Odoo 19 `/json/2` Connector (+ XML-RPC fallback), Evals (`Promptfoo`/Pytest), Archify Diagrams (`Architecture`, `ERD`, `Code Analysis`), and GCP Lean Deploy Runbook | `modules/`, `.archify/`, `.sdm/RUNBOOK.md` | `0` cycles in Archify Code Analysis + all evals & smoke checks pass |

## Verified / Completed (`VERIFIED`)

| ID | Completed Date | Task | Commit / Tag | Verification Proof |
| :--- | :--- | :--- | :--- | :--- |
| `PHASE-0` | `2026-12-29` | Clean repo scaffold (`/home/ahmed/projects/ai_first_platform`), pure `framework/kernel` contracts + Odoo 18+ `ActionRegistry`, fail-fast `Settings`, 3-role RLS DB helpers, multi-branch `Alembic`, parameterized `init_roles.sh`, `ADR-001..003`, `ruff C901<=15`, `mypy`, `import-linter` (3 contracts), and CI RLS Coverage Guard | `0d8549d` (`v0.1.0-phase0`) | `ruff` (`0` errors), `mypy` (`19` files clean), `lint-imports` (`3 kept, 0 broken`), `pytest` (`7 passed in 1.00s` on PG16 `ai_first_platform_test`) |
