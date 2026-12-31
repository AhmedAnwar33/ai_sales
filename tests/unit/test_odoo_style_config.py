from __future__ import annotations

from pathlib import Path

import pytest

from framework.kernel.loader import ModuleLoader, discover_manifests
from framework.runtime.config import Settings, parse_odoo_style_config
from framework.runtime.migrations import discover_migration_locations


@pytest.mark.unit
def test_odoo_style_config_parses_false_host_port_and_multi_addons_path(tmp_path: Path) -> None:
    extra_addons = tmp_path / "vip_addons"
    extra_addons.mkdir()
    conf = tmp_path / "aifw.conf"
    conf.write_text(
        f"""[options]
admin_passwd = mysupersecretpassword
db_host = False
db_port = False
db_name = my_pilot_db
db_user = demo_user
db_password = demo_pass
addons_path = modules,{extra_addons}
http_port = 8019
demo_data = True
""",
        encoding="utf-8",
    )

    parsed = parse_odoo_style_config(conf)
    assert parsed["admin_passwd"] == "mysupersecretpassword"
    assert parsed["app_port"] == 8019
    assert parsed["demo_data"] is True
    assert parsed["database_url"] == "postgresql+psycopg://demo_user:demo_pass@127.0.0.1:5432/my_pilot_db"
    assert parsed["database_owner_url"] == "postgresql+psycopg://demo_user:demo_pass@127.0.0.1:5432/my_pilot_db"
    assert parsed["database_admin_url"] == "postgresql+psycopg://demo_user:demo_pass@127.0.0.1:5432/my_pilot_db"

    cfg = Settings.from_config_file(conf)
    assert cfg.app_port == 8019
    assert cfg.admin_passwd == "mysupersecretpassword"
    assert cfg.demo_data is True
    paths = cfg.resolve_addons_paths(tmp_path)
    assert paths == [(tmp_path / "modules").resolve(), extra_addons.resolve()]


@pytest.mark.unit
def test_odoo_style_config_supports_separate_owner_and_env_precedence(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    conf = tmp_path / "aifw.conf"
    conf.write_text(
        """[options]
db_host = 10.0.0.5
db_port = 5433
db_name = pilot_prod
db_user = app_user
db_password = runtime_pw
db_owner_user = app_owner
db_owner_password = owner_pw
http_port = 8019
""",
        encoding="utf-8",
    )
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("DATABASE_OWNER_URL", raising=False)
    monkeypatch.delenv("DATABASE_ADMIN_URL", raising=False)
    monkeypatch.setenv("AIFW_CONFIG", str(conf))
    monkeypatch.setenv("APP_PORT", "9001")

    cfg = Settings()
    assert cfg.app_port == 9001  # env var takes precedence over aifw.conf
    assert cfg.database_url == "postgresql+psycopg://app_user:runtime_pw@10.0.0.5:5433/pilot_prod"
    assert cfg.database_owner_url == "postgresql+psycopg://app_owner:owner_pw@10.0.0.5:5433/pilot_prod"
    assert cfg.database_admin_url == "postgresql+psycopg://app_owner:owner_pw@10.0.0.5:5433/pilot_prod"


@pytest.mark.unit
def test_multi_addons_path_module_discovery_and_migrations(tmp_path: Path) -> None:
    dir_a = tmp_path / "addons_a"
    dir_b = tmp_path / "addons_b"
    mod_a = dir_a / "mod_alpha"
    mod_b = dir_b / "mod_beta"
    (mod_a / "migrations" / "versions").mkdir(parents=True)
    (mod_b / "migrations" / "versions").mkdir(parents=True)

    (mod_a / "module.toml").write_text(
        'name = "mod_alpha"\nversion = "0.1.0"\ndepends = []\npermissions = []\nenabled_by_default = true\n',
        encoding="utf-8",
    )
    (mod_b / "module.toml").write_text(
        'name = "mod_beta"\nversion = "0.1.0"\ndepends = ["mod_alpha"]\npermissions = []\nenabled_by_default = true\n',
        encoding="utf-8",
    )

    manifests = discover_manifests([dir_a, dir_b])
    assert sorted(manifests.keys()) == ["mod_alpha", "mod_beta"]

    loader = ModuleLoader()
    loaded = loader.load_all([dir_a, dir_b])
    assert [m.name for m in loaded] == ["mod_alpha", "mod_beta"]

    locs = discover_migration_locations(tmp_path, addons_paths=[dir_a, dir_b])
    assert str(mod_a / "migrations" / "versions") in locs
    assert str(mod_b / "migrations" / "versions") in locs
