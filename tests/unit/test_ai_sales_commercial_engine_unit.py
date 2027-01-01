"""Unit tests for v2.0.0-sales commercial campaign engine, providers split, warmup, MIME & preflight."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest

from modules.ai_sales import providers
from modules.ai_sales.adapters_discovery import (
    ApifyActorProvider,
    GooglePlacesProvider,
    IndexedSocialIntentProvider,
    MetaAdLibraryProvider,
)
from modules.ai_sales.adapters_outreach import Email1to1Dispatcher
from modules.ai_sales.preflight import _check_channel_readiness, _check_crm_readiness, _is_public_base_url
from modules.ai_sales.providers_catalog import (
    CAMPAIGN_TEMPLATES,
    DEFAULT_SEQUENCE_STEPS,
    WORKFLOW_STAGES_META,
)
from modules.ai_sales.providers_deliverability import compute_effective_daily_cap
from modules.ai_sales.providers_search import LiveSearchResult, extract_clean_domain


class _CaptureSMTP:
    def __init__(self, host: str, port: int) -> None:
        self.host = host
        self.port = port
        self.sent: list[Any] = []
        self.tls = False

    def __enter__(self) -> _CaptureSMTP:
        return self

    def __exit__(self, *_args: object) -> None:
        return None

    def starttls(self) -> None:
        self.tls = True

    def login(self, _u: str, _p: str) -> None:
        return None

    def send_message(self, msg: Any) -> None:
        self.sent.append(msg)


@pytest.mark.unit
def test_providers_facade_backward_compatibility() -> None:
    assert providers.CAMPAIGN_TEMPLATES is CAMPAIGN_TEMPLATES
    assert providers.DEFAULT_SEQUENCE_STEPS is DEFAULT_SEQUENCE_STEPS
    assert providers.WORKFLOW_STAGES_META is WORKFLOW_STAGES_META
    assert providers.LiveSearchResult is LiveSearchResult
    assert providers.extract_clean_domain("https://www.alrowad.eg/about") == "alrowad.eg"
    assert extract_clean_domain("https://gmail.com", "Test Co", 1).endswith(".eg.local")
    assert all(step.get("angle") for step in DEFAULT_SEQUENCE_STEPS)


@pytest.mark.unit
def test_warmup_daily_cap_ramp_math() -> None:
    now = datetime(2027, 1, 10, 10, 0, tzinfo=UTC)
    assert compute_effective_daily_cap(base_cap=25, warmup_daily_increment=0, now_utc=now) == 25
    assert compute_effective_daily_cap(base_cap=25, warmup_daily_increment=5, warmup_started_at=None, now_utc=now) == 5
    # Day 1 (started today) -> 5
    assert (
        compute_effective_daily_cap(base_cap=25, warmup_daily_increment=5, warmup_started_at=now, now_utc=now) == 5
    )
    # Day 3 (started 2 days ago) -> 15
    assert (
        compute_effective_daily_cap(
            base_cap=25,
            warmup_daily_increment=5,
            warmup_started_at=now - timedelta(days=2),
            now_utc=now,
        )
        == 15
    )
    # Day 10 -> capped at base_cap=25
    assert (
        compute_effective_daily_cap(
            base_cap=25,
            warmup_daily_increment=5,
            warmup_started_at=now - timedelta(days=9),
            now_utc=now,
        )
        == 25
    )
    # Naive datetime handled safely
    assert (
        compute_effective_daily_cap(
            base_cap=25,
            warmup_daily_increment=4,
            warmup_started_at=datetime(2027, 1, 9, 8, 0),
            now_utc=datetime(2027, 1, 10, 10, 0),
        )
        == 8
    )


@pytest.mark.unit
async def test_email_dispatcher_multipart_mime_unsubscribe_and_threading() -> None:
    captured: list[_CaptureSMTP] = []

    def _factory(host: str, port: int) -> _CaptureSMTP:
        srv = _CaptureSMTP(host, port)
        captured.append(srv)
        return srv

    disp = Email1to1Dispatcher(
        smtp_host="smtp.example.com",
        smtp_port=587,
        smtp_user="sales@example.com",
        smtp_password="secret",
        from_email="sales@example.com",
        dry_run=False,
        smtp_factory=_factory,
    )
    unsub = "https://crm.example.com/public/ai-sales/unsubscribe/tok123"
    res = await disp.send(
        to_email="cfo@client.eg",
        subject="Re: تحسين الأنظمة المالية",
        body_text="مرحباً فريق الشركة، نتابع رسالتنا السابقة بخصوص نظام ERP.",
        unsubscribe_url=unsub,
        in_reply_to="<first@example.com>",
        references="<root@example.com> <first@example.com>",
    )
    assert res["status"] == "sent"
    assert res["message_id"].startswith("<") and res["message_id"].endswith(">")
    assert res["in_reply_to"] == "<first@example.com>"
    assert res["references"] == "<root@example.com> <first@example.com>"
    assert len(captured) == 1 and len(captured[0].sent) == 1

    mime = captured[0].sent[0]
    assert mime.is_multipart()
    assert mime["In-Reply-To"] == "<first@example.com>"
    assert mime["References"] == "<root@example.com> <first@example.com>"
    assert mime["List-Unsubscribe"] == f"<{unsub}>"
    assert mime["List-Unsubscribe-Post"] == "List-Unsubscribe=One-Click"

    plain_part = mime.get_body(preferencelist=("plain",))
    html_part = mime.get_body(preferencelist=("html",))
    assert plain_part is not None and unsub in plain_part.get_content()
    assert html_part is not None
    html_text = html_part.get_content()
    assert "dir='rtl'" in html_text
    assert unsub in html_text
    assert "<img" not in html_text  # zero tracking pixels

    # Dry-run also returns message_id and references
    dry = Email1to1Dispatcher(from_email="sales@example.com", dry_run=True)
    dry_res = await dry.send(
        to_email="cfo@client.eg",
        subject="Test",
        body_text="Hello world test body",
        in_reply_to="<a@example.com>",
    )
    assert dry_res["status"] == "dry_run_logged"
    assert dry_res["message_id"].startswith("<")
    assert dry_res["references"] == "<a@example.com>"


@pytest.mark.unit
def test_preflight_channel_agnostic_helpers() -> None:
    assert _is_public_base_url("https://sales.microdatatc.com") is True
    assert _is_public_base_url("http://127.0.0.1:8090") is False
    assert _is_public_base_url("http://localhost:8090") is False
    assert _is_public_base_url("https://app.local") is False
    assert _is_public_base_url("") is False

    # Email channel
    assert _check_channel_readiness(channel="email", dry_run=True, secrets={})["status"] == "warning"
    assert _check_channel_readiness(channel="email", dry_run=False, secrets={})["status"] == "blocker"
    assert (
        _check_channel_readiness(
            channel="email",
            dry_run=False,
            secrets={"smtp_host": "smtp.x.com", "smtp_user": "u", "smtp_password": "p"},
        )["status"]
        == "pass"
    )
    # WhatsApp channel
    assert _check_channel_readiness(channel="whatsapp", dry_run=False, secrets={})["status"] == "blocker"
    assert _check_channel_readiness(channel="whatsapp", dry_run=True, secrets={})["status"] == "warning"
    assert (
        _check_channel_readiness(
            channel="whatsapp",
            dry_run=False,
            secrets={"whatsapp_token": "tok", "whatsapp_phone_number_id": "12345"},
        )["status"]
        == "pass"
    )
    # LinkedIn channel
    assert _check_channel_readiness(channel="linkedin", dry_run=False, secrets={})["status"] == "pass"

    # CRM providers
    assert _check_crm_readiness(crm_provider="odoo19_enterprise", tenant_cfg={"odoo": {"ready": True}}, secrets={})["status"] == "pass"
    assert _check_crm_readiness(crm_provider="odoo19_enterprise", tenant_cfg={"odoo": {"ready": False}}, secrets={})["status"] == "warning"
    assert _check_crm_readiness(crm_provider="hubspot", tenant_cfg={}, secrets={"hubspot_access_token": "tk"})["status"] == "pass"
    assert _check_crm_readiness(crm_provider="hubspot", tenant_cfg={}, secrets={})["status"] == "warning"
    assert _check_crm_readiness(crm_provider="local_only", tenant_cfg={}, secrets={})["status"] == "pass"


@pytest.mark.unit
async def test_discovery_adapters_branches_with_mock_transport() -> None:
    # Empty key returns [] immediately
    assert await GooglePlacesProvider(api_key="").search("construction") == []
    assert await ApifyActorProvider(api_token="").search("construction") == []
    assert await MetaAdLibraryProvider(access_token="").search("construction") == []
    assert await IndexedSocialIntentProvider(brave_api_key="", serper_api_key="").search("ERP") == []

    def _handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "places.googleapis.com" in url:
            return httpx.Response(
                200,
                json={
                    "places": [
                        {
                            "displayName": {"text": "النيل للمقاولات"},
                            "websiteUri": "https://nile-build.eg",
                            "formattedAddress": "New Cairo, Egypt",
                            "nationalPhoneNumber": "+201001112222",
                        },
                        {"displayName": {"text": "شركة برمجيات"}, "websiteUri": "https://soft.eg"},
                    ]
                },
            )
        if "api.apify.com" in url:
            return httpx.Response(
                200,
                json=[
                    {
                        "title": "الصعيد للإنشاءات",
                        "website": "https://saeed-const.eg",
                        "city": "Cairo",
                        "phone": "+201223334444",
                    }
                ],
            )
        if "graph.facebook.com" in url:
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "page_name": "الرياض للتطوير العقاري",
                            "ad_snapshot_url": "https://riyadh-dev.sa/ads/1",
                            "ad_creative_bodies": ["مشروع فلل جديد بالرياض"],
                            "ad_delivery_start_time": "2027-01-01",
                        }
                    ]
                },
            )
        if "google.serper.dev" in url:
            return httpx.Response(
                200,
                json={
                    "organic": [
                        {
                            "title": "مطلوب برنامج ERP لشركة مقاولات",
                            "link": "https://delta-build.eg/post/1",
                            "snippet": "نبحث عن ERP بدل الاكسل",
                        }
                    ]
                },
            )
        return httpx.Response(500, json={"error": "unexpected"})

    transport = httpx.MockTransport(_handler)
    gp = await GooglePlacesProvider(api_key="gp-key", transport=transport).search("construction", country="EG")
    assert len(gp) == 2 and gp[0].domain == "nile-build.eg"

    ap = await ApifyActorProvider(api_token="ap-key", transport=transport).search("construction", country="EG")
    assert len(ap) == 1 and ap[0].domain == "saeed-const.eg"

    ma = await MetaAdLibraryProvider(access_token="ma-key", transport=transport).search("real estate", country="SA")
    assert len(ma) == 1 and ma[0].source_provider == "meta_ads_official"

    soc = await IndexedSocialIntentProvider(serper_api_key="sp-key", transport=transport).search("ERP", country="EG")
    assert len(soc) == 1 and soc[0].domain == "delta-build.eg"

    # Error handling returns [] gracefully
    err_transport = httpx.MockTransport(lambda _r: httpx.Response(502, text="bad gateway"))
    assert await GooglePlacesProvider(api_key="k", transport=err_transport).search("q") == []
    assert await ApifyActorProvider(api_token="k", transport=err_transport).search("q") == []
    assert await MetaAdLibraryProvider(access_token="k", transport=err_transport).search("q") == []
