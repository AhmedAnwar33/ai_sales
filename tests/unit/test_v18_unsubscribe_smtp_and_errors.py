from __future__ import annotations

from typing import Any
from uuid import uuid4

import pytest
from starlette.requests import Request

from framework.kernel.errors import AppError
from framework.web.error_wizard import _wants_html_error, build_error_wizard_payload
from modules.ai_sales.adapters import Email1to1Dispatcher
from modules.ai_sales.service import make_unsubscribe_token, verify_unsubscribe_token


class _FakeSMTP:
    def __init__(self, host: str, port: int) -> None:
        self.host = host
        self.port = port
        self.starttls_called = False
        self.login_args: tuple[str, str] | None = None
        self.sent_messages: list[Any] = []

    def __enter__(self) -> _FakeSMTP:
        return self

    def __exit__(self, *args: object) -> None:
        return None

    def starttls(self) -> None:
        self.starttls_called = True

    def login(self, user: str, password: str) -> None:
        self.login_args = (user, password)

    def send_message(self, msg: Any) -> None:
        self.sent_messages.append(msg)


def _make_request(*, path: str = "/app/test", headers: dict[str, str] | None = None, has_templates: bool = True) -> Request:
    raw_headers = [(k.lower().encode("latin-1"), v.encode("latin-1")) for k, v in (headers or {}).items()]

    class _State:
        templates = object() if has_templates else None
        i18n = None
        settings = None

    class _App:
        state = _State()

    scope: dict[str, Any] = {
        "type": "http",
        "method": "GET",
        "path": path,
        "headers": raw_headers,
        "app": _App(),
    }
    return Request(scope)


def test_unsubscribe_token_roundtrip_and_tamper_rejection() -> None:
    org_id = uuid4()
    lead_id = uuid4()
    secret = "test-secret-key-v18"
    token = make_unsubscribe_token(org_id=org_id, lead_id=lead_id, email="CEO@Company.EG", secret=secret)

    out_org, out_lead, out_email = verify_unsubscribe_token(token, secret=secret)
    assert out_org == org_id
    assert out_lead == lead_id
    assert out_email == "ceo@company.eg"

    # Tampered signature -> 403
    b64, sig = token.split(".")
    bad_sig = ("0" if sig[0] != "0" else "1") + sig[1:]
    with pytest.raises(AppError) as exc_sig:
        verify_unsubscribe_token(f"{b64}.{bad_sig}", secret=secret)
    assert exc_sig.value.status_code == 403

    # Wrong secret -> 403
    with pytest.raises(AppError) as exc_sec:
        verify_unsubscribe_token(token, secret="different-secret")
    assert exc_sec.value.status_code == 403

    # Malformed token -> 400
    with pytest.raises(AppError) as exc_fmt:
        verify_unsubscribe_token("not-a-valid-token", secret=secret)
    assert exc_fmt.value.status_code == 400


@pytest.mark.asyncio
async def test_email_dispatcher_port_465_skips_starttls_and_sets_threading_and_rfc8058() -> None:
    captured: list[_FakeSMTP] = []

    def _factory(host: str, port: int) -> _FakeSMTP:
        inst = _FakeSMTP(host, port)
        captured.append(inst)
        return inst

    dispatcher_ssl = Email1to1Dispatcher(
        smtp_host="smtp.hostinger.com",
        smtp_port=465,
        smtp_user="sales@example.com",
        smtp_password="secret",
        from_email="sales@example.com",
        dry_run=False,
        smtp_factory=_factory,
    )
    res_ssl = await dispatcher_ssl.send(
        to_email="buyer@client.eg",
        subject="Follow-up",
        body_text="Hello there",
        unsubscribe_url="https://app.example.com/public/ai-sales/unsubscribe/tok123",
        in_reply_to="<first-msg@example.com>",
    )
    assert res_ssl["status"] == "sent"
    assert len(captured) == 1
    assert captured[0].starttls_called is False
    assert captured[0].login_args == ("sales@example.com", "secret")
    msg = captured[0].sent_messages[0]
    assert msg["In-Reply-To"] == "<first-msg@example.com>"
    assert msg["References"] == "<first-msg@example.com>"
    assert msg["List-Unsubscribe"] == "<https://app.example.com/public/ai-sales/unsubscribe/tok123>"
    assert msg["List-Unsubscribe-Post"] == "List-Unsubscribe=One-Click"

    # Port 587 must invoke STARTTLS
    dispatcher_tls = Email1to1Dispatcher(
        smtp_host="smtp.gmail.com",
        smtp_port=587,
        smtp_user="sales@example.com",
        smtp_password="secret",
        from_email="sales@example.com",
        dry_run=False,
        smtp_factory=_factory,
    )
    await dispatcher_tls.send(to_email="buyer@client.eg", subject="Hi", body_text="Hello")
    assert len(captured) == 2
    assert captured[1].starttls_called is True


def test_error_wizard_content_negotiation_and_error_id() -> None:
    req_browser = _make_request(path="/switch-org", headers={"Accept": "text/html,application/xhtml+xml"})
    assert _wants_html_error(req_browser) is True

    req_htmx = _make_request(path="/app/contacts", headers={"Accept": "text/html", "HX-Request": "true"})
    assert _wants_html_error(req_htmx) is False

    req_api = _make_request(path="/api/v1/notifications", headers={"Accept": "text/html"})
    assert _wants_html_error(req_api) is False

    req_json = _make_request(path="/app/contacts", headers={"Accept": "application/json"})
    assert _wants_html_error(req_json) is False

    payload = build_error_wizard_payload(
        req_browser,
        kind="server_error",
        status_code=500,
        code="error.unexpected",
        traceback_text="Traceback (most recent call last):\nRuntimeError: boom",
    )
    assert payload["error_id"].startswith("ERR-")
    assert payload["path"] == "/switch-org"
    assert "RuntimeError: boom" in payload["traceback"]
