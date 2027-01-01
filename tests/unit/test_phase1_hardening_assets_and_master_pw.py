from __future__ import annotations

import os
import re
from pathlib import Path

import pytest
from cryptography.fernet import Fernet

from cli.aifw import main as cli_main
from framework.i18n.catalogs import I18nService
from framework.kernel.errors import AppError
from framework.runtime.config import Settings, parse_odoo_style_config, validate_runtime_security
from framework.runtime.db_manager import (
    hash_master_password,
    is_master_password_hashed,
    verify_master_password,
)
from framework.templates.engine import TemplateEngine


@pytest.mark.unit
def test_master_password_argon2id_hash_and_verify() -> None:
    hashed = hash_master_password("SuperMaster#2027")
    assert is_master_password_hashed(hashed) is True
    assert hashed.startswith("$argon2")

    cfg_dev = Settings(app_env="development", admin_passwd=hashed, _env_file=None)  # type: ignore[call-arg]
    verify_master_password(cfg_dev, "SuperMaster#2027")

    with pytest.raises(AppError) as exc_bad:
        verify_master_password(cfg_dev, "WrongMaster#2027")
    assert exc_bad.value.code == "db.master_password_invalid"

    with pytest.raises(AppError) as exc_empty:
        verify_master_password(cfg_dev, "")
    assert exc_empty.value.code == "db.master_password_invalid"

    with pytest.raises(AppError) as exc_short:
        hash_master_password("short")
    assert exc_short.value.code == "db.master_password_too_short"

    cfg_corrupt = Settings(app_env="production", admin_passwd="$argon2id$corrupted", _env_file=None)  # type: ignore[call-arg]
    with pytest.raises(AppError) as exc_corrupt:
        verify_master_password(cfg_corrupt, "SuperMaster#2027")
    assert exc_corrupt.value.code == "db.master_password_invalid"


@pytest.mark.unit
def test_master_password_plaintext_rejected_in_strict_env() -> None:
    cfg_prod_plain = Settings(app_env="production", admin_passwd="PlaintextSecret#2027", _env_file=None)  # type: ignore[call-arg]
    with pytest.raises(AppError) as exc_info:
        verify_master_password(cfg_prod_plain, "PlaintextSecret#2027")
    assert exc_info.value.code == "db.master_password_not_hashed"
    assert exc_info.value.status_code == 403

    cfg_prod_empty = Settings(app_env="production", admin_passwd="", _env_file=None)  # type: ignore[call-arg]
    with pytest.raises(AppError) as exc_empty:
        verify_master_password(cfg_prod_empty, "anything")
    assert exc_empty.value.code == "db.master_password_not_configured"


@pytest.mark.unit
def test_list_db_toggle_defaults_and_strict_env_validation(tmp_path: Path) -> None:
    # Default behavior: enabled in dev/test, disabled in staging/production
    assert Settings(app_env="development", _env_file=None).is_db_manager_enabled is True  # type: ignore[call-arg]
    assert Settings(app_env="test", _env_file=None).is_db_manager_enabled is True  # type: ignore[call-arg]
    assert Settings(app_env="staging", _env_file=None).is_db_manager_enabled is False  # type: ignore[call-arg]
    assert Settings(app_env="production", _env_file=None).is_db_manager_enabled is False  # type: ignore[call-arg]
    assert Settings(app_env="production", list_db=True, _env_file=None).is_db_manager_enabled is True  # type: ignore[call-arg]
    assert Settings(app_env="development", list_db=False, _env_file=None).is_db_manager_enabled is False  # type: ignore[call-arg]

    # Parsed cleanly from aifw.conf
    conf = tmp_path / "aifw.conf"
    conf.write_text("[options]\nlist_db = False\n", encoding="utf-8")
    parsed = parse_odoo_style_config(conf)
    assert parsed["list_db"] is False

    # Fail-fast security validation in production
    fernet_key = Fernet.generate_key().decode("ascii")
    base_prod: dict[str, object] = {
        "app_env": "production",
        "auth_enforce_jwt": True,
        "jwt_secret": "a_very_strong_random_jwt_secret_for_prod_2027_xyz",
        "fernet_master_key": fernet_key,
        "database_url": "postgresql+psycopg://app_user:real_pw_1@db:5432/prod",
        "database_owner_url": "postgresql+psycopg://app_owner:real_pw_2@db:5432/prod",
        "database_admin_url": "postgresql+psycopg://app_admin:real_pw_3@db:5432/prod",
    }

    # Production with list_db disabled (default) and empty admin_passwd -> valid
    validate_runtime_security(Settings(_env_file=None, **base_prod))  # type: ignore[arg-type]

    # Production with plaintext admin_passwd -> rejected at boot
    with pytest.raises(RuntimeError, match="Argon2id hash"):
        validate_runtime_security(Settings(_env_file=None, admin_passwd="NotHashed#2027", **base_prod))  # type: ignore[arg-type]

    # Production with list_db=True and no admin_passwd -> rejected at boot
    with pytest.raises(RuntimeError, match="list_db=True"):
        validate_runtime_security(Settings(_env_file=None, list_db=True, admin_passwd="", **base_prod))  # type: ignore[arg-type]

    # Production with list_db=True and valid Argon2id hash -> accepted
    hashed = hash_master_password("ProdMaster#2027")
    validate_runtime_security(Settings(_env_file=None, list_db=True, admin_passwd=hashed, **base_prod))  # type: ignore[arg-type]


@pytest.mark.unit
def test_cli_hash_master_password_outputs_valid_argon2_hash(capsys: pytest.CaptureFixture[str]) -> None:
    rc = cli_main(["hash-master-password", "--password", "CliMaster#2027"])
    assert rc == 0
    out = capsys.readouterr().out.strip()
    assert is_master_password_hashed(out)
    cfg = Settings(app_env="production", admin_passwd=out, _env_file=None)  # type: ignore[call-arg]
    verify_master_password(cfg, "CliMaster#2027")


@pytest.mark.unit
def test_template_engine_asset_url_auto_hashes_and_recomputes_on_change(tmp_path: Path) -> None:
    static_dir = tmp_path / "static"
    css_dir = static_dir / "css"
    css_dir.mkdir(parents=True)
    css_file = css_dir / "app.css"
    css_file.write_text("body { color: #111; }\n", encoding="utf-8")

    engine = TemplateEngine(i18n=I18nService(default_locale="en"), static_dir=static_dir)

    url1 = engine.asset_url("css/app.css")
    assert re.fullmatch(r"/static/css/app\.css\?v=[0-9a-f]{10}", url1)
    # Normalization of leading `/static/` returns identical URL and hits cache
    assert engine.asset_url("/static/css/app.css") == url1

    # Modify file content & bump mtime -> digest automatically rotates without restart
    css_file.write_text("body { color: #222; background: #fff; }\n", encoding="utf-8")
    st = css_file.stat()
    os.utime(css_file, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000))
    url2 = engine.asset_url("css/app.css")
    assert re.fullmatch(r"/static/css/app\.css\?v=[0-9a-f]{10}", url2)
    assert url2 != url1

    # Missing file and path traversal fall back safely without exposing host files
    assert engine.asset_url("css/does_not_exist.css") == "/static/css/does_not_exist.css"
    assert engine.asset_url("../../etc/passwd") == "/static/../../etc/passwd"
    assert engine.asset_url("") == "/static/"
