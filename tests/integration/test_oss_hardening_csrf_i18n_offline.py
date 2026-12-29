from __future__ import annotations

import re
from pathlib import Path

import httpx
import pytest

from framework.runtime.config import Settings
from framework.web.app import create_app
from framework.web.csrf import CSRF_COOKIE_NAME, CSRF_HEADER_NAME

_REPO_ROOT = Path(__file__).resolve().parents[2]
_INLINE_LOCALE_TERNARY_RE = re.compile(r"if\s+\(?locale(?:\s+or\s+['\"]ar['\"])?\)?\s*==\s*['\"]ar['\"]\s+else")


@pytest.mark.unit
def test_zero_inline_locale_ternaries_and_zero_external_cdns_in_templates() -> None:
    """Enforce strict Babel i18n discipline & 100% offline/vendored JS assets."""
    templates_dir = _REPO_ROOT / "themes" / "tabler_rtl" / "templates"
    offenders: list[str] = []
    for tpl in sorted(templates_dir.rglob("*.html")):
        text = tpl.read_text(encoding="utf-8")
        if _INLINE_LOCALE_TERNARY_RE.search(text):
            offenders.append(str(tpl.relative_to(_REPO_ROOT)))
    assert offenders == [], f"Found forbidden inline locale ternaries (use _('key') instead): {offenders}"

    # Verify zero external CDN references in base.html & login.html and vendored files exist
    for rel in ("themes/tabler_rtl/templates/base.html", "themes/tabler_rtl/templates/auth/login.html"):
        html = (_REPO_ROOT / rel).read_text(encoding="utf-8")
        for cdn in ("unpkg.com", "cdn.jsdelivr.net", "fonts.googleapis.com"):
            assert cdn not in html, f"External CDN {cdn} must be vendored locally in {rel}"

    for js_file in ("htmx.min.js", "alpine.min.js", "Sortable.min.js"):
        assert (_REPO_ROOT / "themes/tabler_rtl/static/vendor/js" / js_file).is_file()


@pytest.mark.integration
async def test_oss_double_submit_csrf_blocks_forged_cookie_post_and_allows_valid_token(
    migrated_test_db: str,
) -> None:
    cfg = Settings(
        app_env="test",
        database_url=migrated_test_db,
        jwt_secret="oss-csrf-test-secret-0123456789-abcdef",
        enable_scheduler=False,
        _env_file=None,
    )
    app = create_app(cfg)
    transport = httpx.ASGITransport(app=app)

    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        boot = await client.post(
            "/api/v1/auth/bootstrap",
            json={
                "org_name": "CSRF Org",
                "org_slug": "csrf-org",
                "admin_email": "csrf@org.eg",
                "admin_password": "Password#1234",
                "admin_name": "CSRF Admin",
            },
        )
        assert boot.status_code == 200

        # Cookie-based browser login via /auth/login
        login_get = await client.get("/auth/login")
        assert login_get.status_code == 200
        csrf_cookie = client.cookies.get(CSRF_COOKIE_NAME)
        assert csrf_cookie and len(csrf_cookie) >= 20

        login_post = await client.post(
            "/auth/login",
            data={"email": "csrf@org.eg", "password": "Password#1234", "org_slug": "csrf-org"},
            follow_redirects=False,
        )
        assert login_post.status_code == 303

        # 1. Forged cookie-authenticated POST WITHOUT CSRF token MUST be blocked (403)
        forged = await client.post(
            "/app/contacts/new",
            data={"full_name": "Forged Lead", "email": "forged@evil.test", "stage": "lead"},
        )
        assert forged.status_code == 403
        assert forged.json()["code"] == "auth.csrf_invalid"

        # 2. Legitimate cookie-authenticated POST WITH matching X-CSRF-Token header succeeds!
        valid = await client.post(
            "/app/contacts/new",
            headers={CSRF_HEADER_NAME: csrf_cookie, "HX-Request": "true"},
            data={"full_name": "Legit Lead", "email": "legit@csrf.eg", "stage": "lead"},
        )
        assert valid.status_code == 204
        assert valid.headers.get("HX-Redirect", "").startswith("/app/contacts/")
