#!/usr/bin/env bash
# Parameterized 3-role PostgreSQL 16 bootstrap (ZERO hardcoded passwords in SQL!)
set -euo pipefail

psql -v ON_ERROR_STOP=1 \
     -v owner_pw="${APP_OWNER_PASSWORD:?APP_OWNER_PASSWORD required}" \
     -v user_pw="${APP_USER_PASSWORD:?APP_USER_PASSWORD required}" \
     -v admin_pw="${APP_ADMIN_PASSWORD:?APP_ADMIN_PASSWORD required}" \
     --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" <<'EOSQL'
CREATE EXTENSION IF NOT EXISTS "pgcrypto";
CREATE EXTENSION IF NOT EXISTS "vector";

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'app_owner') THEN
        CREATE ROLE app_owner LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'app_user') THEN
        CREATE ROLE app_user LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'app_admin') THEN
        CREATE ROLE app_admin LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE BYPASSRLS;
    END IF;
END
$$;

ALTER ROLE app_owner WITH PASSWORD :'owner_pw';
ALTER ROLE app_user  WITH PASSWORD :'user_pw';
ALTER ROLE app_admin WITH PASSWORD :'admin_pw';

GRANT ALL PRIVILEGES ON SCHEMA public TO app_owner;
GRANT USAGE ON SCHEMA public TO app_user, app_admin;
ALTER DEFAULT PRIVILEGES FOR ROLE app_owner IN SCHEMA public
    GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO app_user, app_admin;
ALTER DEFAULT PRIVILEGES FOR ROLE app_owner IN SCHEMA public
    GRANT USAGE, SELECT ON SEQUENCES TO app_user, app_admin;
EOSQL
