from __future__ import annotations

from pathlib import Path

import pytest

from framework.ai.llm_gateway import LiteLLMGateway
from framework.kernel.errors import AppError
from framework.runtime.config import Settings, get_settings, replace_url_db_name
from framework.runtime.db_manager import validate_db_name, verify_master_password


@pytest.mark.unit
def test_litellm_gateway_has_api_key_respects_vault_and_avoids_missing_key_noise(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    cfg = Settings(app_env="development", gemini_api_key="", _env_file=None)  # type: ignore[call-arg]
    gw = LiteLLMGateway(cfg=cfg)

    assert gw.has_api_key("fast") is False
    assert gw.has_api_key("fast", api_key="change_me_placeholder") is False
    assert gw.has_api_key("fast", api_key="AIzaSyRealTenantVaultKey123456") is True


@pytest.mark.unit
def test_settings_with_database_and_env_override(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AIFW_DB_NAME", "pilot_custom_db")
    cfg = get_settings()
    assert cfg.active_db_name == "pilot_custom_db"
    assert cfg.database_url.endswith("/pilot_custom_db")
    assert cfg.database_owner_url.endswith("/pilot_custom_db")
    assert cfg.database_admin_url.endswith("/pilot_custom_db")
    assert replace_url_db_name("postgresql+psycopg://u:p@127.0.0.1:5432/old_db", "new_db").endswith("/new_db")


@pytest.mark.unit
def test_db_manager_validates_names_and_master_password() -> None:
    assert validate_db_name("Pilot_2027-A") == "pilot_2027-a"
    for bad in ("postgres", "template1", "123bad", "drop;table", "a"):
        with pytest.raises(AppError) as exc_info:
            validate_db_name(bad)
        assert exc_info.value.code == "db.invalid_name"

    cfg = Settings(app_env="development", admin_passwd="secret_master_2027", _env_file=None)  # type: ignore[call-arg]
    verify_master_password(cfg, "secret_master_2027")
    with pytest.raises(AppError) as exc_info:
        verify_master_password(cfg, "wrong_pw")
    assert exc_info.value.status_code == 403


@pytest.mark.unit
def test_base_html_switch_org_uses_request_submit_and_app_router_syncs_csrf() -> None:
    repo = Path(__file__).resolve().parents[2]
    base_html = (repo / "themes" / "tabler_rtl" / "templates" / "base.html").read_text(encoding="utf-8")
    assert "this.form.requestSubmit" in base_html
    router_js = (repo / "themes" / "tabler_rtl" / "static" / "js" / "app_router.js").read_text(encoding="utf-8")
    assert "syncAllPostForms" in router_js
    assert "htmx:afterSwap" in router_js
