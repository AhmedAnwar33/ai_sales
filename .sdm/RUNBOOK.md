# System Runbook & Usage Guide / دليل تشغيل واستخدام النظام

- **Project:** `ai_first_platform`
- **Last Verified:** `2026-12-29T14:09:00Z` @ `0d8549d` (`v0.1.0-phase0`)

---

## 1. Prerequisites
- **Python `3.12+`** (verified `3.12.3`)
- **PostgreSQL 16 + `pgvector`** (verified `16.16` on `127.0.0.1:5432`)
- **Docker** (verified `29.3.1` for Lean/Enterprise Compose)

## 2. Local Setup & Verification

`[VERIFIED @ 0d8549d on 2026-12-29]`

```bash
cd /home/ahmed/projects/ai_first_platform
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"
```

## 3. Run All Quality Gates (Lint + Typecheck + Architecture Contracts + Tests)

`[VERIFIED @ 0d8549d on 2026-12-29]`

```bash
cd /home/ahmed/projects/ai_first_platform
make check
```
Runs:
1. `.venv/bin/ruff check framework modules tests migrations` (`C901 <= 15`)
2. `.venv/bin/mypy framework modules`
3. `.venv/bin/lint-imports` (`3` architectural contracts, `0` cycles)
4. `.venv/bin/pytest -v` (unit + isolated PG16 `alembic upgrade heads` + `/health` + CI RLS Coverage Guard)

## 4. Start Local Development Server (Phase 0 Health Check)

`[UNVERIFIED — app factory verified via httpx ASGITransport in pytest]`

```bash
cd /home/ahmed/projects/ai_first_platform
.venv/bin/uvicorn framework.web.app:create_app --factory --host 127.0.0.1 --port 8090 --reload
```
