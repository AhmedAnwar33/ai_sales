# System Runbook & Usage Guide / دليل تشغيل واستخدام النظام

- **Project:** `ai_first_platform`
- **Last Verified:** `2026-12-29T17:15:00Z` @ `114b1c5` (`v0.4.0-phase3`)

---

## 1. Prerequisites
- **Python `3.12+`** (verified `3.12.3`)
- **PostgreSQL 16 + `pgvector`** (verified `16.16` on `127.0.0.1:5432`)
- **Docker** (verified `29.3.1` for Lean/Enterprise Compose)

## 2. Local Setup & Verification

`[VERIFIED @ 114b1c5 on 2026-12-29]`

```bash
cd /home/ahmed/projects/ai_first_platform
python3 -m venv .venv
.venv/bin/pip install -e ".[dev,admin]"
```

## 3. Run All Quality Gates (Lint + Typecheck + Architecture Contracts + Tests)

`[VERIFIED @ 114b1c5 on 2026-12-29]`

```bash
cd /home/ahmed/projects/ai_first_platform
make check
```
Runs:
1. `.venv/bin/ruff check framework modules cli tests migrations` (`C901 <= 15`)
2. `.venv/bin/mypy framework modules cli` (`42` files)
3. `.venv/bin/lint-imports` (`3` architectural contracts, `0` cycles, zero `framework -> modules` imports)
4. `.venv/bin/pytest -v` (`22` tests: Phase 0..3 unit + PG16 multi-branch migrations + `NOBYPASSRLS` FORCE RLS isolation + Contacts module CRUD & disable-module proof)

## 4. Platform CLI (`aifw`) — Scaffold & Multi-Branch Migrations

`[VERIFIED @ 114b1c5 on 2026-12-29]`

```bash
# Scaffold a new isolated FORCE-RLS business module
.venv/bin/aifw new-module sales_crm --title-en "Sales CRM" --title-ar "المبيعات" --path sales

# Upgrade core + all enabled module Alembic branches together
.venv/bin/aifw db-upgrade
# or: make migrate
```

To disable a module without touching code:
```bash
DISABLED_MODULES=contacts_demo .venv/bin/uvicorn framework.web.app:create_app --factory --port 8090
```

## 5. Start Local Development Server

`[UNVERIFIED — app factory verified via httpx ASGITransport in pytest]`

```bash
cd /home/ahmed/projects/ai_first_platform
.venv/bin/uvicorn framework.web.app:create_app --factory --host 127.0.0.1 --port 8090 --reload
```
