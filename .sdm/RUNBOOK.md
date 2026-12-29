# System Runbook & Usage Guide / دليل تشغيل واستخدام النظام

- **Project:** `ai_first_platform`
- **Last Verified:** `2026-12-29T16:35:00Z` @ `d65d455` (`v0.2.0-phase1`)

---

## 1. Prerequisites
- **Python `3.12+`** (verified `3.12.3`)
- **PostgreSQL 16 + `pgvector`** (verified `16.16` on `127.0.0.1:5432`)
- **Docker** (verified `29.3.1` for Lean/Enterprise Compose)

## 2. Local Setup & Verification

`[VERIFIED @ d65d455 on 2026-12-29]`

```bash
cd /home/ahmed/projects/ai_first_platform
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"
```

## 3. Run All Quality Gates (Lint + Typecheck + Architecture Contracts + Tests)

`[VERIFIED @ d65d455 on 2026-12-29]`

```bash
cd /home/ahmed/projects/ai_first_platform
make check
```
Runs:
1. `.venv/bin/ruff check framework modules tests migrations` (`C901 <= 15`)
2. `.venv/bin/mypy framework modules` (`27` files)
3. `.venv/bin/lint-imports` (`3` architectural contracts, `0` cycles)
4. `.venv/bin/pytest -v` (`13` tests: unit + isolated PG16 `alembic upgrade heads` as owner + runtime tests as real `NOSUPERUSER NOBYPASSRLS` role `ai_first_app_user` + CI RLS Coverage Guard + Auth/RBAC/Vault/API Keys)

## 4. Phase 1 Auth & Org Security API Endpoints

Verified via `httpx.ASGITransport` integration tests (`tests/integration/test_phase1_auth_rls_rbac.py`):

- `POST /api/v1/auth/bootstrap` — Create initial Organization + `tenant_admin` + seed default PyCasbin RBAC policies
- `POST /api/v1/auth/login` — Argon2id login returning Bearer JWT + HttpOnly rotating refresh cookie (`aifw_refresh_token`)
- `POST /api/v1/auth/refresh` — Rotate refresh token (replay of any revoked token revokes the entire `family_id`)
- `POST /api/v1/auth/logout` — Revoke refresh token & clear auth cookies
- `GET /api/v1/auth/me` — Return verified `OrgContext` (never trusts `org_id` from URL/body)
- `POST /api/v1/org/users`, `GET /api/v1/org/users` — Manage org users (`users:write` / `users:read`)
- `POST /api/v1/org/api-keys` — Issue scoped `sk_live_<org_hex>_<rand>` API keys operating inside `FORCE RLS` (`api_keys:write`)
- `PUT /api/v1/org/secrets/{namespace}/{secret_key}`, `GET /api/v1/org/secrets/{namespace}/{secret_key}` — `MultiFernet` tenant-encrypted secrets (`secrets:write` / `secrets:read`)
- `GET /api/v1/org/audit-logs` — Tenant-isolated audit trail (`audit:read`)

## 5. Start Local Development Server

`[UNVERIFIED — app factory verified via httpx ASGITransport in pytest]`

```bash
cd /home/ahmed/projects/ai_first_platform
.venv/bin/uvicorn framework.web.app:create_app --factory --host 127.0.0.1 --port 8090 --reload
```
