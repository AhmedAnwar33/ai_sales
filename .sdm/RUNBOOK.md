# System Runbook & Usage Guide / دليل تشغيل واستخدام النظام

- **Project:** `ai_first_platform`
- **Last Verified:** `2026-12-29T17:02:00Z` @ `a30bffa` (`v0.3.0-phase2`)

---

## 1. Prerequisites
- **Python `3.12+`** (verified `3.12.3`)
- **PostgreSQL 16 + `pgvector`** (verified `16.16` on `127.0.0.1:5432`)
- **Docker** (verified `29.3.1` for Lean/Enterprise Compose)

## 2. Local Setup & Verification

`[VERIFIED @ a30bffa on 2026-12-29]`

```bash
cd /home/ahmed/projects/ai_first_platform
python3 -m venv .venv
.venv/bin/pip install -e ".[dev,admin]"
```

## 3. Run All Quality Gates (Lint + Typecheck + Architecture Contracts + Tests)

`[VERIFIED @ a30bffa on 2026-12-29]`

```bash
cd /home/ahmed/projects/ai_first_platform
make check
```
Runs:
1. `.venv/bin/ruff check framework modules tests migrations` (`C901 <= 15`)
2. `.venv/bin/mypy framework modules` (`33` files)
3. `.venv/bin/lint-imports` (`3` architectural contracts, `0` cycles)
4. `.venv/bin/pytest -v` (`18` tests: unit + PG16 `alembic upgrade heads` + `NOBYPASSRLS` FORCE RLS isolation + Auth/RBAC/Vault/API Keys + Babel RTL/LTR + Jinja2 Dual Engine + Odoo 18+ Dual-Mode `/app/*` SSR/HTMX + Isolated `/admin`)

## 4. Web & Admin Routes (Phase 2 Verified)

- **Clean Odoo 18+ Workspace URLs:**
  - `GET /app` — Workspace Dashboard
  - `GET /app/users?view=list|kanban&q=...&page=1` — Users List/Kanban view
  - `GET /app/users/new` — Creation view
  - `GET /app/users/<record_id>` — Deep-linkable Detail view
  - `GET /app/audit-logs`, `GET /app/api-keys`, `GET /app/action-core-system-info` — Declarative & fallback action routes
  - `GET /app/*` — SPA Catch-all Fallback serving authenticated app shell (`Vary: HX-Request, Accept-Language`)
- **Authentication & Language:**
  - `GET /auth/login?next=/app/...`, `POST /auth/login`, `POST /auth/logout`
  - `GET /set-lang/ar?next=...`, `GET /set-lang/en?next=...` (or `?lang=ar|en`)
- **Isolated Platform Superadmin Panel:**
  - `GET /admin/` & `GET /admin/login` — `Starlette-Admin` backed by dedicated `DATABASE_ADMIN_URL`, CSRF double-submit cookies, and strict `is_superadmin=True` guard.

## 5. Start Local Development Server

`[UNVERIFIED — app factory verified via httpx ASGITransport in pytest]`

```bash
cd /home/ahmed/projects/ai_first_platform
.venv/bin/uvicorn framework.web.app:create_app --factory --host 127.0.0.1 --port 8090 --reload
```
