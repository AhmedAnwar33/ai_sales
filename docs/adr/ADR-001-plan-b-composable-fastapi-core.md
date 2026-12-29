# ADR-001: Adopt Plan B Composable FastAPI Core Instead of FBA

- **Status:** Accepted
- **Date:** 2026-12-29

## Context
We need a reusable, SaaS-clean Python-first platform core supporting multi-tenancy (PostgreSQL `FORCE RLS`), granular RBAC, i18n (Arabic RTL / English LTR), decoupled templates, and plug-and-play business modules.

## Decision
Adopt **Plan B (Composable FastAPI Core)** directly using battle-tested, MIT/Apache-2.0/BSD libraries:
- `FastAPI` + `Pydantic v2` + `SQLAlchemy 2.0` + `Alembic` (multi-branch per module)
- `PostgreSQL 16` with 3 roles (`app_owner`, `app_user NOBYPASSRLS`, `app_admin BYPASSRLS`) and `FORCE RLS`
- `PyCasbin` (domain RBAC), `pluggy` (module hooks), `Babel` (6-form Arabic plurals + RTL), `Jinja2` + `HTMX` + `Tabler RTL`, and `Starlette-Admin`
- Strict architecture enforcement from Day 1 via `import-linter` and `ruff` (`C901 <= 15`).

## Rejected Alternative
`fastapi-best-architecture` (FBA): rejected to avoid Chinese-centric upstream documentation, Vue/Vben Admin frontend split vs React/HTMX, and application-level tenancy rather than native RLS-first design. `SQLModel` is also excluded from the core to keep SQLAlchemy 2.0 ORM models cleanly decoupled from API schemas.

## Review Trigger
Revisit only if an independent evaluation proves a Python multi-tenant SaaS core with native RLS, Arabic RTL, and zero license restrictions outperforms this composable stack.
