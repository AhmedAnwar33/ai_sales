# Contributing to AI-First Application Platform (`ai_first_platform`)

Welcome! Whether you are on our internal engineering team or an external open-source contributor, please follow these engineering rules so the platform stays fast, isolated, and clean.

## Non-Negotiable Architecture Rules (Enforced by CI)

1. **Zero-Trust `FORCE RLS` on Every Tenant Table:**
   - Every table storing tenant-scoped data MUST inherit `TenantMixin`, include an `org_id` column, and enable `ALTER TABLE ... ENABLE ROW LEVEL SECURITY` + `FORCE ROW LEVEL SECURITY` + a `tenant_isolation` policy in its Alembic migration.
   - `tests/integration/test_phase0_db_and_rls_guard.py` automatically fails CI if any public table outside `GLOBAL_TABLES` lacks `FORCE RLS`.
2. **Strict 7-Layer Dependency Boundaries (`import-linter`):**
   - `framework.kernel` must stay 100% pure Python (never imports FastAPI, SQLAlchemy, or upward layers).
   - `framework.*` must NEVER import anything from `modules.*` (all business modules attach via `pluggy` hooks in `module.toml` + `plugin.py`).
   - Layer order inside `framework`: `web -> ai -> templates -> i18n -> security -> runtime -> kernel`.
3. **Code Quality & Complexity Gate (`make check`):**
   - Every Pull Request must pass `make check` with zero errors:
     - `ruff check` (`C901` max McCabe complexity `<= 15`)
     - `mypy` (strict static typing across `framework`, `modules`, `cli`)
     - `lint-imports` (`3` contracts kept, `0` broken)
     - `pytest -v` (unit + real PostgreSQL 16 `NOBYPASSRLS` integration + eval suites)
4. **No Hardcoded Secrets & Clean-Room IP:**
   - Never commit `.env`, API keys, or real tenant credentials.
   - Keep all code 100% clean-room original or built on permissive (`MIT` / `Apache-2.0` / `BSD`) dependencies.

## Workflow for Adding a Business Module

```bash
.venv/bin/aifw new-module my_app --title-ar "تطبيقي" --title-en "My App" --path my-app
.venv/bin/aifw db-upgrade
make check
```

See [`DEVELOPER_GUIDE.md`](./DEVELOPER_GUIDE.md) for the complete architecture and module authoring reference.
