from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from framework.i18n.catalogs import I18nService, compile_po_to_mo, parse_accept_language
from framework.i18n.context import current_locale_var
from framework.kernel.manifest import ActionDefinition, ActionRegistry
from framework.templates.engine import TemplateEngine
from framework.web.routes_web import sanitize_next_url


@pytest.mark.unit
def test_babel_po_compilation_translations_and_directions() -> None:
    compiled = compile_po_to_mo()
    assert compiled >= 2

    i18n = I18nService(default_locale="ar")
    assert i18n.gettext("nav.dashboard", locale="ar") == "لوحة التحكم"
    assert i18n.gettext("nav.dashboard", locale="en") == "Dashboard"
    assert i18n.direction("ar") == "rtl"
    assert i18n.direction("en") == "ltr"

    # Formatting via Babel
    assert "2026" in i18n.format_date(date(2026, 12, 29), locale="en")
    assert "1,250" in i18n.format_currency(1250, "EGP", locale="en")


@pytest.mark.unit
def test_locale_resolution_priority_and_accept_language() -> None:
    i18n = I18nService(default_locale="ar")
    assert parse_accept_language("fr-FR,en-US;q=0.9,ar;q=0.8") == "en"
    assert parse_accept_language("ar-EG,ar;q=0.9,en;q=0.7") == "ar"
    assert parse_accept_language("de-DE") is None

    assert i18n.resolve_locale(query_lang="en", cookie_lang="ar", accept_language="ar") == "en"
    assert i18n.resolve_locale(query_lang=None, cookie_lang="en", accept_language="ar") == "en"
    assert i18n.resolve_locale(query_lang=None, cookie_lang=None, accept_language="en-GB,en;q=0.9") == "en"
    assert i18n.resolve_locale() == "ar"


@pytest.mark.unit
def test_template_engine_ui_autoescape_vs_prompt_raw_and_theme_override(tmp_path: Path) -> None:
    i18n = I18nService(default_locale="ar")
    reg = ActionRegistry(prefix="/app")
    reg.register(
        ActionDefinition(id="demo.contacts", module="demo", path="contacts", model="contact", title_key="nav.users")
    )

    engine = TemplateEngine(i18n=i18n, action_registry=reg, theme_name="tabler_rtl")

    # UI / HTML email autoescapes untrusted input and translates via ContextVar
    tok = current_locale_var.set("en")
    try:
        rendered_html = engine.render_ui("emails/welcome.html.j2", {"greeting": "<script>alert(1)</script>"})
    finally:
        current_locale_var.reset(tok)
    assert "AI-First Application Platform" in rendered_html
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in rendered_html
    assert "<script>" not in rendered_html

    # AI prompt environment does NOT HTML-escape code/quotes
    rendered_prompt = engine.render_prompt(
        "system_base.j2",
        {"org_name": "Acme & Co", "locale": "ar", "role": "analyst", "instructions": 'Run "a < b"'},
    )
    assert 'Acme & Co' in rendered_prompt
    assert 'Run "a < b"' in rendered_prompt

    # Theme override takes precedence over core templates
    custom_theme_dir = tmp_path / "custom_theme" / "templates" / "emails"
    custom_theme_dir.mkdir(parents=True)
    (custom_theme_dir / "welcome.html.j2").write_text("CUSTOM THEME OVERRIDE", encoding="utf-8")
    custom_engine = TemplateEngine(i18n=i18n, theme_name="custom_theme", themes_root=tmp_path)
    assert custom_engine.render_ui("emails/welcome.html.j2") == "CUSTOM THEME OVERRIDE"


@pytest.mark.unit
def test_sanitize_next_url_blocks_open_redirects() -> None:
    assert sanitize_next_url("/app/users/46?view=form") == "/app/users/46?view=form"
    assert sanitize_next_url("https://evil.com/phish") == "/app"
    assert sanitize_next_url("//evil.com/phish") == "/app"
    assert sanitize_next_url("/\\evil.com") == "/app"
    assert sanitize_next_url("/auth/logout") == "/app"
    assert sanitize_next_url(None) == "/app"
