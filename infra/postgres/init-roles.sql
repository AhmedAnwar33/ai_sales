-- 3-Role Zero-Trust PostgreSQL 16 Bootstrap for ai_first_platform
-- 1) app_owner: owns schema & runs Alembic DDL migrations
-- 2) app_user : NOSUPERUSER NOBYPASSRLS runtime role (enforces FORCE RLS)
-- 3) app_admin: isolated superadmin role strictly for /admin console

CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS pgcrypto;

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'app_user') THEN
        CREATE ROLE app_user LOGIN PASSWORD 'change_me_app_user'
            NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'app_admin') THEN
        CREATE ROLE app_admin LOGIN PASSWORD 'change_me_app_admin'
            NOSUPERUSER NOCREATEDB NOCREATEROLE BYPASSRLS;
    END IF;
END
$$;

GRANT CONNECT ON DATABASE ai_first_platform TO app_user, app_admin;
GRANT USAGE ON SCHEMA public TO app_user, app_admin;
ALTER DEFAULT PRIVILEGES FOR ROLE app_owner IN SCHEMA public
    GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO app_user, app_admin;
ALTER DEFAULT PRIVILEGES FOR ROLE app_owner IN SCHEMA public
    GRANT USAGE, SELECT ON SEQUENCES TO app_user, app_admin;

CREATE SCHEMA IF NOT EXISTS langgraph_state AUTHORIZATION app_owner;
GRANT USAGE, CREATE ON SCHEMA langgraph_state TO app_user;
ALTER DEFAULT PRIVILEGES FOR ROLE app_owner IN SCHEMA langgraph_state
    GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO app_user;
