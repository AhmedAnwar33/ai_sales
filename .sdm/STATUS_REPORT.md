# Project Status Report / تقرير حالة المشروع

- **Project:** `ai_first_platform`
- **Repository Root:** `/home/ahmed/projects/ai_first_platform`
- **Audit Timestamp:** `2026-12-29T16:35:00Z`
- **Git State:** Branch `main` @ `d65d455` (`v0.2.0-phase1`)
- **Drift Since Last Audit:** Phase 1 implemented, verified, and tagged (`0d8549d` → `d65d455`)

---

## 1. أين وصلنا؟ (Where Are We?)

- **Current Phase:** **`Phase 1: Security, 3-Role FORCE RLS & PyCasbin RBAC` — COMPLETED & VERIFIED (`v0.2.0-phase1`)**.
- **Next Active Phase:** **`Phase 2: i18n (Babel RTL/LTR), Jinja2 Templates, Odoo 18+ /app/* Dual-Mode SSR/HTMX Router & Starlette-Admin`**.
- **Overall Evidence Summary:**
  - `VERIFIED_WORKING`: `10` (Phase 0 contracts + Phase 1 Argon2id Auth, Rotating Refresh + Reuse Detection, Scoped API Keys, PyCasbin Domain RBAC, MultiFernet Vault Rotation, 3-Role PostgreSQL `FORCE RLS` verified under real `NOSUPERUSER NOBYPASSRLS` role)
  - `STATICALLY_PRESENT_UNVERIFIED`: `0`
  - `PARTIAL_OR_STUB`: `0`
  - `BROKEN`: `0`
  - `NOT_STARTED`: `4` (`Phase 2`..`Phase 5` tracked in `.sdm/TASKS.md`)

---

## 2. ما الذي يعمل فعلياً؟ (Verified Working — Proof Required)

| Component | Code Evidence | Verification Command / Proof | Commit |
| :--- | :--- | :--- | :--- |
| **Static Lint + McCabe `C901 <= 15`** | `pyproject.toml`, `framework/`, `tests/`, `migrations/` | `.venv/bin/ruff check framework modules tests migrations` → `All checks passed!` (`exit 0`) | `d65d455` |
| **Static Type Checking (`mypy`)** | `framework/`, `modules/` (`27` files) | `.venv/bin/mypy framework modules` → `Success: no issues found in 27 source files` (`exit 0`) | `d65d455` |
| **Architecture Layer Contracts (`import-linter`)** | `pyproject.toml` (`3` contracts) | `.venv/bin/lint-imports` → `Contracts: 3 kept, 0 broken` (`49` files, `126` deps) | `d65d455` |
| **Core Schema & Migration `0002` + CI RLS Coverage Guard** | `framework/security/models.py`, `migrations/core/versions/0002_phase1_auth_rbac_rls.py` | `alembic upgrade heads` (`4` global tables + `4` `ENABLE+FORCE RLS` tables) + `test_ci_rls_coverage_guard` PASSED | `d65d455` |
| **Argon2id Auth, JWT & Rotating Refresh Reuse Detection** | `framework/security/{passwords,tokens,service}.py`, `framework/web/routes_auth.py` | `pytest -v` (`test_phase1_security_unit`, `test_phase1_auth_rls_rbac`) — replay returns `401` (`auth.refresh_token_reused`) & revokes full `family_id` | `d65d455` |
| **Real `NOBYPASSRLS` Cross-Tenant `FORCE RLS` Isolation** | `framework/runtime/db.py`, `tests/conftest.py` (`ai_first_app_user`) | Verified `rolsuper=false, rolbypassrls=false`; `unscoped_transaction` sees `0` rows; Org B sees `0` rows of Org A (`404` HTTP + empty SQL) | `d65d455` |
| **PyCasbin Multi-Tenant Domain RBAC & Scoped API Keys** | `framework/security/rbac.py`, `framework/web/auth_deps.py` | Viewer blocked (`403`); API key scoped to `audit:read` succeeds on `/org/audit-logs`, blocked (`403`) on `/org/secrets`, tampered org prefix rejected (`401`) | `d65d455` |
| **`MultiFernet` Vault & Zero-Downtime Key Rotation** | `framework/security/vault.py` | `test_multifernet_vault_encryption_and_zero_downtime_rotation` PASSED (`k1` → `k2,k1` → `rotate()` → `k2` only + prod fail-fast) | `d65d455` |

- **Raw Verification Log:** `.sdm/evidence/20261229-phase1-make-check.log` (`13 passed, 0 failed, 0 skipped`).

---

## 3. ما الخطوة التالية؟ (Next Phase)

1. **[P0] `PHASE-2` — i18n (`Babel` RTL/LTR), `Jinja2` Templates, Odoo 18+ `/app/*` Dual-Mode SSR/HTMX Router & `/admin` `Starlette-Admin`**
   - **Scope:** `framework/i18n/` (`LocaleMiddleware` + `Babel` `.po/.mo` catalogs for `ar` RTL / `en` LTR), `framework/templates/` (UI + Prompt + Email template loaders), `themes/tabler_rtl/`, Odoo 18+ clean path router `/app/<path>[/<id>|/new]` (`Vary: HX-Request, Accept-Language`, `?next=` safe redirect, HTMX OOB breadcrumbs/title, SPA catch-all fallback), and `/admin` `Starlette-Admin` (isolated via `DATABASE_ADMIN_URL`).
   - **Acceptance Gate:** `make check` (`ruff` + `mypy` + `lint-imports` + `pytest`) passes `100%` including SSR `F5` vs `HX-Request` partial, `Vary` header, `ar ↔ en` switching, and `/app/*` fallback tests.
