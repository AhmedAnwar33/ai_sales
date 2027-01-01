"""Live external vendor smoke tests (ZERO mocks) for SMTP, IMAP, LiteLLM/Gemini, Odoo 19 & DNS.

Run explicitly with sandbox credentials:
    make test-smoke-live
or:
    .venv/bin/pytest -o addopts="" -m smoke_live -v -s

Excluded from default `pytest` / `make check` via `pyproject.toml` `addopts`.
"""

from __future__ import annotations

import imaplib
import os
import smtplib
from uuid import uuid4

import pytest
from pydantic import BaseModel, Field

from framework.ai.llm_gateway import LiteLLMGateway
from framework.runtime.config import get_settings
from modules.ai_sales.adapters import Email1to1Dispatcher
from modules.ai_sales.engine import lint_outreach_copy
from modules.ai_sales.providers import audit_domain_health
from modules.odoo_connector.client import OdooConnectionConfig, OdooConnectorClient


class _LiveDraftOut(BaseModel):
    subject: str = Field(min_length=4, max_length=180)
    body: str = Field(min_length=20, max_length=2500)


@pytest.mark.smoke_live
async def test_live_smtp_auth_and_optional_send() -> None:
    host = os.environ.get("SMOKE_SMTP_HOST", "").strip()
    user = os.environ.get("SMOKE_SMTP_USER", "").strip()
    password = os.environ.get("SMOKE_SMTP_PASSWORD", "").strip()
    port = int(os.environ.get("SMOKE_SMTP_PORT", "587"))
    to_addr = os.environ.get("SMOKE_SMTP_TO", "").strip()
    from_addr = os.environ.get("SMOKE_SMTP_FROM", user).strip()

    if not host:
        pytest.skip("SMOKE_SMTP_HOST not configured — set SMOKE_SMTP_HOST/PORT/USER/PASSWORD to run live SMTP smoke")

    if to_addr:
        dispatcher = Email1to1Dispatcher(
            smtp_host=host,
            smtp_port=port,
            smtp_user=user,
            smtp_password=password,
            from_email=from_addr or "smoke@example.local",
            dry_run=False,
        )
        res = await dispatcher.send(
            to_email=to_addr,
            subject="[AI-First Platform] Live SMTP Smoke Test",
            body_text="Live SMTP smoke verification from ai_first_platform.",
            unsubscribe_url="https://example.com/public/ai-sales/unsubscribe/smoke",
        )
        assert res["status"] == "sent"
        assert res["message_id"].startswith("<")
    else:
        factory = smtplib.SMTP_SSL if port == 465 else smtplib.SMTP
        with factory(host, port, timeout=15) as server:
            if port != 465:
                server.starttls()
            if user and password:
                server.login(user, password)
            code, _ = server.noop()
            assert code == 250


@pytest.mark.smoke_live
def test_live_imap_login_and_inbox_select() -> None:
    host = os.environ.get("SMOKE_IMAP_HOST", "").strip()
    user = os.environ.get("SMOKE_IMAP_USER", "").strip()
    password = os.environ.get("SMOKE_IMAP_PASSWORD", "").strip()
    port = int(os.environ.get("SMOKE_IMAP_PORT", "993"))

    if not (host and user and password):
        pytest.skip("SMOKE_IMAP_HOST/USER/PASSWORD not configured — skipping live IMAP smoke")

    conn = imaplib.IMAP4_SSL(host, port)
    try:
        typ, _ = conn.login(user, password)
        assert typ == "OK"
        sel_typ, _ = conn.select("INBOX")
        assert sel_typ == "OK"
        srch_typ, data = conn.search(None, "UNSEEN")
        assert srch_typ == "OK"
        assert isinstance(data, list)
    finally:
        conn.logout()


@pytest.mark.smoke_live
async def test_live_litellm_structured_outreach_draft() -> None:
    api_key = (os.environ.get("SMOKE_LLM_API_KEY") or os.environ.get("GEMINI_API_KEY") or "").strip()
    if not api_key or api_key.startswith("change_me"):
        pytest.skip("SMOKE_LLM_API_KEY / GEMINI_API_KEY not configured — skipping live LLM smoke")

    cfg = get_settings()
    gw = LiteLLMGateway(cfg=cfg)
    prompt = (
        "اكتب رسالة تواصل B2B عربية احترافية مختصرة (55 إلى 95 كلمة، بدون روابط URL) "
        "لشركة مقاولات تعتمد على الإكسل وتبحث عن نظام مستخلصات متكامل."
    )
    draft, usage = await gw.complete_structured(
        [{"role": "user", "content": prompt}],
        _LiveDraftOut,
        org_id=uuid4(),
        model_alias="fast",
        max_retries=1,
        api_key=api_key,
    )
    assert len(draft.subject) >= 4
    assert len(draft.body) >= 20
    assert lint_outreach_copy(draft.body, evidence_refs=["NO_ERP_DETECTED"], is_first_touch=True) == []
    assert isinstance(usage, dict)


@pytest.mark.smoke_live
async def test_live_odoo19_crm_read() -> None:
    url = os.environ.get("SMOKE_ODOO_URL") or os.environ.get("ODOO_URL", "")
    db = os.environ.get("SMOKE_ODOO_DB") or os.environ.get("ODOO_DB", "")
    api_key = os.environ.get("SMOKE_ODOO_API_KEY") or os.environ.get("ODOO_API_KEY", "")
    username = os.environ.get("SMOKE_ODOO_USERNAME") or os.environ.get("ODOO_USERNAME", "")

    if not (url.strip() and db.strip() and api_key.strip()):
        pytest.skip("SMOKE_ODOO_URL/DB/API_KEY not configured — skipping live Odoo 19 smoke")

    client = OdooConnectorClient(
        OdooConnectionConfig(base_url=url.strip(), database=db.strip(), api_key=api_key.strip(), username=username.strip())
    )
    rows, protocol = await client.call_model("crm.lead", "search_read", payload={"domain": [], "fields": ["id", "name"], "limit": 3})
    assert isinstance(rows, list)
    assert protocol in {"json2", "xmlrpc"}


@pytest.mark.smoke_live
async def test_live_domain_deliverability_dns_audit() -> None:
    domain = os.environ.get("SMOKE_DOMAIN", "").strip()
    if not domain:
        pytest.skip("SMOKE_DOMAIN not configured — set SMOKE_DOMAIN=example.com to run live DNS audit")
    report = await audit_domain_health(domain)
    assert report["domain"] == domain.lower()
    assert "score" in report
