# Security Policy

## Defense-in-Depth Architecture

`ai_first_platform` enforces multi-tenant isolation at every layer:

1. **3-Role PostgreSQL 16 Model:**
   - `app_owner` (`DATABASE_OWNER_URL`): executes DDL / Alembic migrations only.
   - `app_user` (`DATABASE_URL`, `NOSUPERUSER NOBYPASSRLS`): executes all runtime application queries under `ENABLE + FORCE ROW LEVEL SECURITY`.
   - `app_admin` (`DATABASE_ADMIN_URL`): restricted solely to the isolated superadmin `/admin` console.
2. **Fail-Fast Production Preflight:**
   - When `APP_ENV` is `staging` or `production`, `validate_runtime_security()` aborts startup unless `AUTH_ENFORCE_JWT=true`, `JWT_SECRET` is a strong 32+ character secret, `FERNET_MASTER_KEY` is valid, and no placeholder DB credentials remain.
3. **Authentication & Secrets:**
   - Passwords hashed with **Argon2id**.
   - Rotating opaque Refresh Tokens with family-level reuse revocation.
   - Tenant credentials encrypted with **MultiFernet** (zero-downtime key rotation).
   - **Record-Level Scope** (`RecordScopePolicy`) restricts sales reps (`member`/`viewer`) to their own records above tenant RLS.

## Reporting a Vulnerability

Please do **not** open a public GitHub issue for security vulnerabilities. Contact the repository maintainers privately with reproduction details and affected endpoints so a fix can be prepared responsibly.
