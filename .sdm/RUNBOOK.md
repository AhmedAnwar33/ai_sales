# System Runbook & Usage Guide / دليل تشغيل واستخدام النظام

- **Project:** `ai_first_platform`
- **Last Verified:** `2026-12-29T17:30:00Z` @ `02cf147` (**`v1.0.0`**)

---

## 1. Prerequisites
- **Python `3.12+`** (verified `3.12.3`)
- **PostgreSQL 16 + `pgvector`** (verified `16.16` on `127.0.0.1:5432`)
- **Docker** (verified `29.3.1` for Lean/Enterprise Compose & Cloud Run image builds)

## 2. Local Setup & Verification

`[VERIFIED @ 02cf147 on 2026-12-29]`

```bash
cd /home/ahmed/projects/ai_first_platform
python3 -m venv .venv
.venv/bin/pip install -e ".[dev,admin,ai]"
```

## 3. Run All Quality Gates (Lint + Typecheck + Architecture Contracts + Tests + Evals)

`[VERIFIED @ 02cf147 on 2026-12-29]`

```bash
cd /home/ahmed/projects/ai_first_platform
make check
```
Runs:
1. `.venv/bin/ruff check framework modules cli tests migrations` (`C901 <= 15`)
2. `.venv/bin/mypy framework modules cli` (`52` files)
3. `.venv/bin/lint-imports` (`3` architectural contracts, `0` cycles)
4. `.venv/bin/pytest -v` (`29` tests across Phases 0..5: Unit, PG16 `NOBYPASSRLS` FORCE RLS Integration, and AI/Odoo Evals)

## 4. Platform CLI (`aifw`) & Local Dev Server

```bash
# Scaffold a new isolated FORCE-RLS business module
.venv/bin/aifw new-module sales_crm --title-en "Sales CRM" --title-ar "المبيعات" --path sales

# Upgrade core + all enabled module Alembic branches
.venv/bin/aifw db-upgrade

# Start local dev server [UNVERIFIED — app verified via httpx ASGITransport]
.venv/bin/uvicorn framework.web.app:create_app --factory --host 127.0.0.1 --port 8090 --reload
```

## 5. Production Deployment (Docker & Google Cloud Run <= \$10/month)

- **Multi-stage Dockerfile:** `infra/docker/Dockerfile`
- **Local Lean Compose (PG16 + optional `app` profile):**
  ```bash
  docker compose -f infra/docker/docker-compose.lean.yml up -d
  # Or full stack (PG16 + App):
  docker compose -f infra/docker/docker-compose.lean.yml --profile full up -d --build
  ```
- **GCP Cloud Run + Secret Manager Step-by-Step Guide:** see `docs/GCP_LEAN_DEPLOY_RUNBOOK.md`.
