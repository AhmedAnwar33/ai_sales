from __future__ import annotations

import configparser
import os
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlparse, urlunparse

from cryptography.fernet import Fernet
from pydantic_settings import BaseSettings, PydanticBaseSettingsSource, SettingsConfigDict

_DEV_JWT_DEFAULT = "dev_only_replace_with_32_plus_random_bytes_in_prod"
_DEFAULT_CONF_NAME = "aifw.conf"
_FALSY_VALUES = {"false", "no", "off", "0", "none", ""}
_TRUTHY_VALUES = {"true", "yes", "on", "1"}

_DIRECT_INI_KEY_MAP: dict[str, str] = {
    "admin_passwd": "admin_passwd",
    "list_db": "list_db",
    "db_manager_enabled": "list_db",
    "app_env": "app_env",
    "http_host": "app_host",
    "http_interface": "app_host",
    "app_host": "app_host",
    "http_port": "app_port",
    "app_port": "app_port",
    "default_locale": "default_locale",
    "addons_path": "addons_path",
    "modules_dir": "modules_dir",
    "disabled_modules": "disabled_modules",
    "demo_data": "demo_data",
    "database_url": "database_url",
    "database_owner_url": "database_owner_url",
    "database_admin_url": "database_admin_url",
    "auth_enforce_jwt": "auth_enforce_jwt",
    "jwt_secret": "jwt_secret",
    "fernet_master_key": "fernet_master_key",
    "auth_login_max_attempts": "auth_login_max_attempts",
    "auth_login_lockout_seconds": "auth_login_lockout_seconds",
    "auth_login_ip_max_attempts": "auth_login_ip_max_attempts",
    "trusted_proxy_ips": "trusted_proxy_ips",
    "aegra_base_url": "aegra_base_url",
    "litellm_default_model": "litellm_default_model",
    "litellm_embedding_model": "litellm_embedding_model",
    "gemini_api_key": "gemini_api_key",
    "langfuse_host": "langfuse_host",
    "langfuse_public_key": "langfuse_public_key",
    "langfuse_secret_key": "langfuse_secret_key",
    "enable_scheduler": "enable_scheduler",
    "scheduler_poll_seconds": "scheduler_poll_seconds",
}

_BOOL_FIELDS = {"list_db", "demo_data", "auth_enforce_jwt", "enable_scheduler"}
_INT_FIELDS = {
    "app_port",
    "auth_login_max_attempts",
    "auth_login_lockout_seconds",
    "auth_login_ip_max_attempts",
    "scheduler_poll_seconds",
}


def _odoo_is_false(value: str | None) -> bool:
    return (value or "").strip().lower() in _FALSY_VALUES


def _coerce_ini_value(field_name: str, raw: str) -> Any:
    val = raw.strip()
    if field_name in _BOOL_FIELDS:
        low = val.lower()
        if low in _TRUTHY_VALUES:
            return True
        if low in _FALSY_VALUES:
            return False
        return val
    if field_name in _INT_FIELDS:
        return int(val)
    return val


def _build_pg_url(*, user: str, password: str, host: str, port: int, db_name: str) -> str:
    safe_user = quote(user, safe="")
    safe_pw = quote(password, safe="")
    return f"postgresql+psycopg://{safe_user}:{safe_pw}@{host}:{port}/{db_name}"


def replace_url_db_name(url: str, db_name: str) -> str:
    """Return a copy of a PostgreSQL SQLAlchemy/psycopg URL pointing at `db_name`."""
    parsed = urlparse(url)
    clean_db = db_name.strip().lstrip("/")
    return urlunparse(parsed._replace(path=f"/{clean_db}"))


def extract_url_db_name(url: str) -> str:
    """Extract the database name from a PostgreSQL SQLAlchemy/psycopg URL."""
    return urlparse(url).path.lstrip("/")


def _synthesize_db_urls(opts: dict[str, str], mapped: dict[str, Any]) -> None:
    db_user = opts.get("db_user", "").strip()
    db_password = opts.get("db_password", "").strip()
    db_owner_user = opts.get("db_owner_user", "").strip()
    db_owner_password = opts.get("db_owner_password", "").strip()
    db_admin_user = opts.get("db_admin_user", "").strip()
    db_admin_password = opts.get("db_admin_password", "").strip()

    if not any((db_user, db_owner_user, db_admin_user)):
        return

    raw_host = opts.get("db_host", "False")
    host = "127.0.0.1" if _odoo_is_false(raw_host) else raw_host.strip()
    raw_port = opts.get("db_port", "False")
    port = 5432 if _odoo_is_false(raw_port) else int(raw_port.strip())
    raw_db_name = opts.get("db_name", "")
    db_name = "ai_first_platform_dev" if _odoo_is_false(raw_db_name) else raw_db_name.strip()

    if db_user and "database_url" not in mapped:
        mapped["database_url"] = _build_pg_url(
            user=db_user, password=db_password, host=host, port=port, db_name=db_name
        )

    eff_owner_user = db_owner_user or db_user
    eff_owner_pw = db_owner_password if db_owner_user else db_password
    if eff_owner_user and "database_owner_url" not in mapped:
        mapped["database_owner_url"] = _build_pg_url(
            user=eff_owner_user, password=eff_owner_pw, host=host, port=port, db_name=db_name
        )

    eff_admin_user = db_admin_user or eff_owner_user
    eff_admin_pw = db_admin_password if db_admin_user else eff_owner_pw
    if eff_admin_user and "database_admin_url" not in mapped:
        mapped["database_admin_url"] = _build_pg_url(
            user=eff_admin_user, password=eff_admin_pw, host=host, port=port, db_name=db_name
        )


def parse_odoo_style_config(config_path: Path) -> dict[str, Any]:
    """Parse an Odoo-style `[options]` INI file into Settings field values."""
    parser = configparser.ConfigParser(interpolation=None)
    with config_path.open("r", encoding="utf-8") as fh:
        parser.read_file(fh)
    if not parser.has_section("options"):
        return {}

    opts = {k.strip().lower(): v.strip() for k, v in parser.items("options")}
    mapped: dict[str, Any] = {}
    for ini_key, field_name in _DIRECT_INI_KEY_MAP.items():
        if ini_key in opts:
            mapped[field_name] = _coerce_ini_value(field_name, opts[ini_key])

    _synthesize_db_urls(opts, mapped)
    mapped["config_file"] = str(config_path.resolve())
    return mapped


def resolve_config_file() -> Path | None:
    """Resolve `AIFW_CONFIG` env var or default `./aifw.conf` if present."""
    explicit = os.environ.get("AIFW_CONFIG", "").strip()
    if explicit:
        path = Path(explicit).expanduser()
        if not path.is_file():
            raise FileNotFoundError(f"AIFW_CONFIG file not found: {path}")
        return path
    cwd_candidate = Path.cwd() / _DEFAULT_CONF_NAME
    if cwd_candidate.is_file():
        return cwd_candidate
    repo_candidate = Path(__file__).resolve().parents[2] / _DEFAULT_CONF_NAME
    if repo_candidate.is_file():
        return repo_candidate
    return None


class _OdooConfigSettingsSource(PydanticBaseSettingsSource):
    """Pydantic settings source backed by an Odoo-style `[options]` INI file (`aifw.conf`)."""

    def __init__(self, settings_cls: type[BaseSettings], *, allow_auto_discover: bool) -> None:
        super().__init__(settings_cls)
        self._data: dict[str, Any] = {}
        explicit = os.environ.get("AIFW_CONFIG", "").strip()
        if explicit or allow_auto_discover:
            cfg_path = resolve_config_file()
            if cfg_path is not None:
                self._data = parse_odoo_style_config(cfg_path)

    def get_field_value(self, field: Any, field_name: str) -> tuple[Any, str, bool]:
        if field_name in self._data:
            return self._data[field_name], field_name, False
        return None, field_name, False

    def __call__(self) -> dict[str, Any]:
        return dict(self._data)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    config_file: str = ""
    admin_passwd: str = ""
    list_db: bool | None = None
    app_env: str = "development"
    app_host: str = "127.0.0.1"
    app_port: int = 8090
    default_locale: str = "ar"
    addons_path: str = ""
    modules_dir: str = "modules"
    disabled_modules: str = ""
    demo_data: bool = False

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

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        allow_auto = getattr(dotenv_settings, "env_file", None) is not None
        odoo_conf_source = _OdooConfigSettingsSource(settings_cls, allow_auto_discover=allow_auto)
        return (
            init_settings,
            env_settings,
            odoo_conf_source,
            dotenv_settings,
            file_secret_settings,
        )

    @classmethod
    def from_config_file(cls, config_path: str | Path, **overrides: Any) -> Settings:
        """Load Settings directly from an explicit Odoo-style `[options]` config file."""
        parsed = parse_odoo_style_config(Path(config_path).expanduser())
        parsed.update(overrides)
        return cls(_env_file=None, **parsed)  # type: ignore[call-arg]

    @property
    def is_strict_env(self) -> bool:
        return self.app_env.strip().lower() in {"production", "prod", "staging"}

    @property
    def is_db_manager_enabled(self) -> bool:
        """Odoo-style `list_db` toggle: disabled by default in staging/production."""
        if self.list_db is not None:
            return bool(self.list_db)
        return not self.is_strict_env

    @property
    def active_db_name(self) -> str:
        return extract_url_db_name(self.database_url)

    def with_database(self, db_name: str) -> Settings:
        """Return a shallow copy of Settings pointing all 3 PostgreSQL roles at `db_name`."""
        return self.model_copy(
            update={
                "database_url": replace_url_db_name(self.database_url, db_name),
                "database_owner_url": replace_url_db_name(self.database_owner_url, db_name),
                "database_admin_url": replace_url_db_name(self.database_admin_url, db_name),
            }
        )

    def resolve_addons_paths(self, base_dir: Path) -> list[Path]:
        """Resolve comma-separated `addons_path` (or fallback `modules_dir`) into absolute Paths."""
        raw = self.addons_path.strip() or self.modules_dir.strip() or "modules"
        anchor = Path(self.config_file).parent if self.config_file else base_dir
        resolved: list[Path] = []
        seen: set[Path] = set()
        for entry in raw.split(","):
            token = entry.strip()
            if not token:
                continue
            p = Path(token).expanduser()
            full = p if p.is_absolute() else (anchor / p).resolve()
            if full not in seen:
                seen.add(full)
                resolved.append(full)
        return resolved


def get_settings() -> Settings:
    cfg = Settings()
    override_db = os.environ.get("AIFW_DB_NAME", "").strip()
    if override_db:
        cfg = cfg.with_database(override_db)
    return cfg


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
    admin_pw = active.admin_passwd.strip()
    if admin_pw:
        if admin_pw == "change_me_super_admin_password" or not admin_pw.startswith("$argon2"):
            raise RuntimeError(
                "ADMIN_PASSWD must be stored as an Argon2id hash in staging/production "
                "(generate one via `aifw hash-master-password`)"
            )
    elif active.is_db_manager_enabled:
        raise RuntimeError(
            "ADMIN_PASSWD (Argon2id hash) is required when list_db=True in staging/production"
        )
