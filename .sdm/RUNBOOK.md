# Verified Operations & Usage Runbook — `ai_first_platform` (`v1.5.0`)

## 1. Prerequisites
- **Python:** `3.12+`
- **PostgreSQL:** `16+` with `pgvector` extension (`CREATE EXTENSION IF NOT EXISTS vector;`)
- **System Libraries (WeasyPrint PDF):** `libpango-1.0-0`, `libpangocairo-1.0-0`, `libcairo2`

## 2. Environment Setup & Install `[VERIFIED @ 09b43bb]`

```bash
cp .env.example .env
python3 -m venv .venv
.venv/bin/pip install -e ".[ai,admin,dev]"
```

Required environment variables (see `.env.example`):
- `DATABASE_OWNER_URL`: PostgreSQL owner role for Alembic DDL migrations
- `DATABASE_URL`: Runtime `NOSUPERUSER NOBYPASSRLS` role (`app_user`)
- `DATABASE_ADMIN_URL`: Superadmin pool strictly for `/admin`
- `JWT_SECRET` (32+ chars in prod) & `FERNET_MASTER_KEY` (required in staging/production)

## 3. Database Migrations (Core + All Module Branches) `[VERIFIED @ 09b43bb]`

```bash
.venv/bin/aifw db-upgrade
```

## 4. Full Quality & Security Verification Gate `[VERIFIED @ 09b43bb]`

```bash
make check
```
Runs `ruff check`, `mypy`, `lint-imports` (3 architectural contracts), and `pytest -v` (37 tests including PostgreSQL `FORCE RLS` Coverage Guard & WeasyPrint PDF export).

## 5. Start Local Server `[VERIFIED @ 09b43bb]`

```bash
.venv/bin/uvicorn framework.web.app:create_app --factory --host 127.0.0.1 --port 8090
```

Key Live Endpoints:
- Health Check: `http://127.0.0.1:8090/health`
- Main Web App (Odoo 18+ Clean URLs): `http://127.0.0.1:8090/app`
- Contacts List (Search / Group By / Favorites): `http://127.0.0.1:8090/app/contacts?view=list&group_by=stage`
- Contacts Drag & Drop Kanban: `http://127.0.0.1:8090/app/contacts?view=kanban`
- Event Automation Rules & Telemetry: `http://127.0.0.1:8090/app/automations`
- Scheduled Jobs (Cron / Interval + Run Now): `http://127.0.0.1:8090/app/jobs`
- Superadmin Console: `http://127.0.0.1:8090/admin`
- OpenAPI Docs: `http://127.0.0.1:8090/docs`

## 6. Scaffold a New Business Module `[VERIFIED @ 09b43bb]`

```bash
.venv/bin/aifw new-module my_module --title-ar "وحدتي" --title-en "My Module" --path my-module
.venv/bin/aifw db-upgrade
```
