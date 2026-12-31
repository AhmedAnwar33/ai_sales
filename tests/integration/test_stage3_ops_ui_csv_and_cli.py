"""Tests for Stage 3: OPS-001 (Docker WeasyPrint), OPS-002 (Langfuse & logging), NEXT-005 (API Keys/Approvals UI + CSV), NEXT-006 (aifw bootstrap)."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient
from pydantic import BaseModel

from cli.aifw import bootstrap_organization_cli
from framework.ai.llm_gateway import LiteLLMGateway
from framework.runtime.config import Settings
from framework.web.app import create_app
from framework.web.csrf import CSRF_COOKIE_NAME, CSRF_HEADER_NAME

_REPO_ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.unit
def test_dockerfile_installs_weasyprint_libs_and_compiles_i18n() -> None:
    dockerfile = (_REPO_ROOT / "infra" / "docker" / "Dockerfile").read_text(encoding="utf-8")
    for pkg in ("libpango-1.0-0", "libpangocairo-1.0-0", "libcairo2", "libharfbuzz-subset0", "pybabel compile"):
        assert pkg in dockerfile, f"Missing {pkg} in infra/docker/Dockerfile"

    compose = (_REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    for role in ("DATABASE_OWNER_URL", "DATABASE_URL", "DATABASE_ADMIN_URL"):
        assert role in compose


@pytest.mark.unit
async def test_langfuse_observability_config_and_zero_silent_except_pass() -> None:
    class _Out(BaseModel):
        ok: bool

    cfg = Settings(
        app_env="test",
        langfuse_host="https://langfuse.example.com",
        langfuse_public_key="pk-lf-test",
        langfuse_secret_key="sk-lf-test",
        _env_file=None,
    )

    async def _fake(_m: str, _msgs: list[dict[str, str]]) -> tuple[str, dict[str, Any]]:
        return json.dumps({"ok": True}), {"total_tokens": 12, "estimated_cost_usd": 0.0}

    gw = LiteLLMGateway(cfg=cfg, completion_fn=_fake)
    assert gw.is_langfuse_enabled is True
    parsed, meta = await gw.complete_structured([{"role": "user", "content": "hi"}], _Out, org_id=uuid4())
    assert parsed.ok is True
    assert meta["langfuse_enabled"] is True

    # Ensure no silent `except Exception:\n  pass` blocks remain in ai_sales adapters/providers/service
    silent_re = re.compile(r"except\s+Exception\s*:\s*\n\s+pass\b")
    for rel in ("modules/ai_sales/adapters.py", "modules/ai_sales/providers.py", "modules/ai_sales/service.py"):
        src = (_REPO_ROOT / rel).read_text(encoding="utf-8")
        assert silent_re.search(src) is None, f"Silent except Exception: pass found in {rel}"


@pytest.mark.integration
async def test_stage3_cli_bootstrap_api_keys_approvals_ui_and_csv_import(
    migrated_test_db: str,
) -> None:
    cfg = Settings(
        app_env="test",
        database_url=migrated_test_db,
        jwt_secret="stage3-ops-ui-cli-secret-0123456789-abcdef",
        enable_scheduler=False,
        _env_file=None,
    )

    # 1. NEXT-006: Bootstrap organization via CLI helper (`aifw bootstrap`)
    boot_res = await bootstrap_organization_cli(
        org_slug="stage3-cli-org",
        org_name="Stage3 CLI Corp",
        admin_email="cli-admin@stage3.eg",
        admin_name="CLI Admin",
        admin_password="Password#1234",
        default_locale="ar",
        cfg=cfg,
    )
    assert boot_res["org_slug"] == "stage3-cli-org"

    app = create_app(cfg)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        # Cookie-based browser login with CSRF token
        await client.get("/auth/login")
        csrf_cookie = client.cookies.get(CSRF_COOKIE_NAME) or ""
        assert csrf_cookie
        login_post = await client.post(
            "/auth/login",
            data={"email": "cli-admin@stage3.eg", "password": "Password#1234", "org_slug": "stage3-cli-org"},
            follow_redirects=False,
        )
        assert login_post.status_code == 303

        # Also obtain bearer token for API calls
        tok = (
            await client.post(
                "/api/v1/auth/login",
                json={"email": "cli-admin@stage3.eg", "password": "Password#1234", "org_slug": "stage3-cli-org"},
            )
        ).json()["access_token"]
        api_headers = {"Authorization": f"Bearer {tok}"}

        # 2. NEXT-005: /app/api-keys UI create -> authenticate -> revoke -> blocked (401)
        keys_page = await client.get("/app/api-keys")
        assert keys_page.status_code == 200
        assert 'data-action-id="core.api_keys"' in keys_page.text

        create_res = await client.post(
            "/app/api-keys/new",
            headers={CSRF_HEADER_NAME: csrf_cookie},
            data={"name": "CI Automation Key", "scopes": "ai_sales:read,ai_sales:write", "expires_days": "30"},
        )
        assert create_res.status_code == 200
        m = re.search(r"(sk_live_[A-Za-z0-9_\-]+)", create_res.text)
        assert m is not None, "Newly created raw API key must be displayed once in UI"
        raw_api_key = m.group(1)

        # Authenticate using generated API key
        me_key = await client.get("/api/v1/auth/me", headers={"X-API-Key": raw_api_key})
        assert me_key.status_code == 200
        assert me_key.json()["role"] == "api_key"

        # List API keys via REST & revoke via Web UI
        listed = (await client.get("/api/v1/org/api-keys", headers=api_headers)).json()["api_keys"]
        assert len(listed) == 1
        key_id = listed[0]["id"]

        rev_res = await client.post(
            f"/app/api-keys/{key_id}/revoke",
            headers={CSRF_HEADER_NAME: csrf_cookie},
            follow_redirects=False,
        )
        assert rev_res.status_code == 303

        # Revoked key must now be rejected with HTTP 401
        me_after = await client.get("/api/v1/auth/me", headers={"X-API-Key": raw_api_key})
        assert me_after.status_code == 401

        # 3. NEXT-005: /app/approvals UI directly approves a waiting LangGraph HITL run
        started = (
            await client.post(
                "/api/v1/ai/runs",
                headers=api_headers,
                json={"graph_name": "stage3_hitl_agent", "payload": {"action": "send_quote", "amount": 50000}},
            )
        ).json()
        assert started["status"] == "awaiting_approval"
        thread_id = started["thread_id"]

        appr_page = await client.get("/app/approvals")
        assert appr_page.status_code == 200
        assert thread_id in appr_page.text
        assert f"/app/approvals/{thread_id}/decide" in appr_page.text

        decide = await client.post(
            f"/app/approvals/{thread_id}/decide",
            headers={CSRF_HEADER_NAME: csrf_cookie},
            data={"approved": "1", "note": "Approved from Web UI"},
            follow_redirects=False,
        )
        assert decide.status_code == 303

        appr_after = await client.get("/app/approvals")
        assert appr_after.status_code == 200
        runs = (await client.get("/api/v1/ai/runs", headers=api_headers)).json()["runs"]
        run_row = next(r for r in runs if r["thread_id"] == thread_id)
        assert run_row["status"] == "completed"

        # Also test REST DELETE /api/v1/org/api-keys/{key_id}
        key2 = (
            await client.post(
                "/api/v1/org/api-keys",
                headers=api_headers,
                json={"name": "REST Revoke Key", "scopes": ["ai_sales:read"]},
            )
        ).json()
        del_res = await client.delete(f"/api/v1/org/api-keys/{key2['id']}", headers=api_headers)
        assert del_res.status_code == 200
        assert del_res.json()["id"] == key2["id"]

        # 4. NEXT-005: CSV bulk import of leads with deduplication & 3-axis scoring
        csv_body = (
            "company_name,domain,sector,country,city,estimated_employees,current_erp,signal_text\n"
            "شركة النيل للهندسة,nile-eng.eg,construction,EG,Cairo,180,Excel,مطلوب محاسب مقاولات ومستخلصات\n"
            "شركة النيل مكررة,nile-eng.eg,construction,EG,Cairo,180,Excel,duplicate domain\n"
            "مصنع الخليج الحديث,gulf-mfg.sa,manufacturing,SA,Riyadh,240,Legacy,توسع خط إنتاج جديد\n"
            ",empty.eg,construction,EG,Cairo,50,Excel,\n"
        )
        imp = await client.post(
            "/api/v1/ai-sales/leads/import-csv",
            headers=api_headers,
            json={"csv_text": csv_body},
        )
        assert imp.status_code == 201
        imp_data = imp.json()
        assert imp_data["imported_count"] == 2
        assert imp_data["skipped_count"] == 2
        assert {lead["domain"] for lead in imp_data["leads"]} == {"nile-eng.eg", "gulf-mfg.sa"}
