from __future__ import annotations

from cryptography.fernet import Fernet
from pydantic_settings import BaseSettings, SettingsConfigDict

_DEV_JWT_DEFAULT = "dev_only_replace_with_32_plus_random_bytes_in_prod"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    app_env: str = "development"
    app_host: str = "127.0.0.1"
    app_port: int = 8090
    default_locale: str = "ar"
    modules_dir: str = "modules"
    disabled_modules: str = ""

    # 3-Role PostgreSQL 16 URLs
    database_url: str = "postgresql+psycopg://app_user:change_me_app_user@127.0.0.1:5432/ai_first_platform"
    database_owner_url: str = "postgresql+psycopg://app_owner:change_me_app_owner@127.0.0.1:5432/ai_first_platform"
    database_admin_url: str = "postgresql+psycopg://app_admin:change_me_app_admin@127.0.0.1:5432/ai_first_platform"

    # Security
    auth_enforce_jwt: bool = True
    jwt_secret: str = _DEV_JWT_DEFAULT
    fernet_master_key: str = ""
    auth_login_max_attempts: int = 5
    auth_login_lockout_seconds: int = 300
    auth_login_ip_max_attempts: int = 25
    trusted_proxy_ips: str = "127.0.0.1,::1"

    # AI Engine (Phase 4+)
    aegra_base_url: str = "http://127.0.0.1:2026"
    litellm_default_model: str = "gemini/gemini-2.5-flash-lite"
    litellm_embedding_model: str = "gemini/text-embedding-004"
    gemini_api_key: str = ""
    langfuse_host: str = ""
    langfuse_public_key: str = ""
    langfuse_secret_key: str = ""

    # P1 Background Scheduler
    enable_scheduler: bool = True
    scheduler_poll_seconds: int = 15

    @property
    def is_strict_env(self) -> bool:
        return self.app_env.strip().lower() in {"production", "prod", "staging"}


def get_settings() -> Settings:
    return Settings()


def _validate_fernet_keys(raw_keys: str) -> None:
    keys = [k.strip() for k in raw_keys.split(",") if k.strip()]
    if not keys:
        raise RuntimeError("FERNET_MASTER_KEY must be explicitly configured in staging/production")
    for key in keys:
        try:
            Fernet(key.encode("utf-8"))
        except Exception as exc:
            raise RuntimeError("Invalid FERNET_MASTER_KEY format in staging/production") from exc


def validate_runtime_security(cfg: Settings | None = None) -> None:
    """Fail-fast security preflight check executed at boot in staging/production."""
    active = cfg or get_settings()
    if not active.is_strict_env:
        return
    if not active.auth_enforce_jwt:
        raise RuntimeError("AUTH_ENFORCE_JWT must be True in staging/production")
    secret = active.jwt_secret.strip()
    if len(secret) < 32 or secret == _DEV_JWT_DEFAULT or "change_me" in secret.lower():
        raise RuntimeError("JWT_SECRET must be a strong 32+ char secret in staging/production")
    _validate_fernet_keys(active.fernet_master_key)
    for field_name in ("database_url", "database_owner_url", "database_admin_url"):
        val = getattr(active, field_name)
        if "change_me_" in val:
            raise RuntimeError(f"{field_name.upper()} must not use placeholder credentials in staging/production")
