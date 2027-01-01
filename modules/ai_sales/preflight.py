"""Channel-agnostic Pre-Launch Preflight Readiness Gate and Campaign ROI & Unit Economics."""

from __future__ import annotations

import os
from typing import Any
from urllib.parse import urlparse
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from framework.ai.models import RagDocument
from framework.kernel.errors import AppError
from framework.runtime.automation_models import ScheduledJob
from framework.runtime.config import get_settings
from framework.runtime.db import tenant_transaction
from framework.security.service import AuthService
from modules.ai_sales.models import (
    LeadDecisionMaker,
    OutreachMessage,
    SalesCampaign,
    SalesLead,
    SalesWorkflowRun,
)
from modules.ai_sales.providers import audit_domain_health
from modules.ai_sales.settings_service import DEFAULT_WORKFLOW_CONFIG, AISalesSettingsService

_LOCAL_HOSTS = frozenset({"", "localhost", "127.0.0.1", "0.0.0.0", "::1"})


def _is_public_base_url(url: str) -> bool:
    raw = (url or "").strip()
    if not raw.startswith(("http://", "https://")):
        return False
    host = (urlparse(raw).hostname or "").strip().lower()
    return bool(host) and host not in _LOCAL_HOSTS and not host.endswith(".local")


def _check_channel_readiness(
    *,
    channel: str,
    dry_run: bool,
    secrets: dict[str, str],
) -> dict[str, Any]:
    if channel == "email":
        has_smtp = bool(secrets.get("smtp_host") and secrets.get("smtp_user") and secrets.get("smtp_password"))
        if dry_run:
            return {
                "code": "channel_readiness",
                "label": "Email Channel (SMTP)",
                "status": "warning",
                "weight": 20,
                "detail": "Dry-run enabled (safe logging mode; disable dry-run for live SMTP delivery)",
            }
        if not has_smtp:
            return {
                "code": "channel_readiness",
                "label": "Email Channel (SMTP)",
                "status": "blocker",
                "weight": 20,
                "detail": "Live email mode requires smtp_host, smtp_user, and smtp_password in tenant vault",
            }
        return {
            "code": "channel_readiness",
            "label": "Email Channel (SMTP)",
            "status": "pass",
            "weight": 20,
            "detail": f"SMTP configured ({secrets.get('smtp_host')})",
        }
    if channel == "whatsapp":
        has_wa = bool(secrets.get("whatsapp_token") and secrets.get("whatsapp_phone_number_id"))
        return {
            "code": "channel_readiness",
            "label": "WhatsApp Business Cloud API",
            "status": "pass" if has_wa else ("warning" if dry_run else "blocker"),
            "weight": 20,
            "detail": "WhatsApp Cloud credentials configured" if has_wa else "Missing whatsapp_token or phone_number_id",
        }
    return {
        "code": "channel_readiness",
        "label": "LinkedIn Assisted Queue",
        "status": "pass",
        "weight": 20,
        "detail": "Human-assisted LinkedIn queue ready ($0)",
    }


def _check_crm_readiness(*, crm_provider: str, tenant_cfg: dict[str, Any], secrets: dict[str, str]) -> dict[str, Any]:
    if crm_provider == "odoo19_enterprise":
        ok = bool(tenant_cfg.get("odoo", {}).get("ready"))
        return {
            "code": "crm_readiness",
            "label": "CRM Handover (Odoo 19)",
            "status": "pass" if ok else "warning",
            "weight": 10,
            "detail": "Odoo 19 connection configured" if ok else "Odoo 19 credentials not configured in vault",
        }
    if crm_provider == "hubspot":
        ok = bool(secrets.get("hubspot_access_token"))
        return {
            "code": "crm_readiness",
            "label": "CRM Handover (HubSpot)",
            "status": "pass" if ok else "warning",
            "weight": 10,
            "detail": "HubSpot token configured" if ok else "HubSpot access token missing (will run in preview mode)",
        }
    return {
        "code": "crm_readiness",
        "label": "CRM Handover (Local Pipeline)",
        "status": "pass",
        "weight": 10,
        "detail": "Local Kanban & Inbox handover active",
    }


async def run_campaign_preflight(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    org_id: UUID,
    campaign_id: UUID,
    auth_service: AuthService | None = None,
    dns_lookup_fn: Any | None = None,
) -> dict[str, Any]:
    """Evaluate channel-agnostic pre-launch readiness for a commercial campaign."""
    async with tenant_transaction(org_id, session_factory) as session:
        camp = (
            await session.execute(select(SalesCampaign).where(SalesCampaign.id == campaign_id))
        ).scalar_one_or_none()
        if camp is None:
            raise AppError("ai_sales.campaign_not_found", status_code=404)
        camp_name = camp.name
        wf_cfg = {**DEFAULT_WORKFLOW_CONFIG, **dict(camp.workflow_config_json or {})}
        min_score = int(wf_cfg.get("min_score_threshold") or 40)

        rag_docs_count = int((await session.execute(select(func.count(RagDocument.id)))).scalar_one() or 0)
        active_workers = set(
            (
                await session.execute(
                    select(ScheduledJob.name).where(
                        ScheduledJob.is_active.is_(True),
                        ScheduledJob.name.in_(("ai_sales:imap_poller", "ai_sales:sequence_drip")),
                    )
                )
            ).scalars().all()
        )
        qualified_leads_count = int(
            (
                await session.execute(
                    select(func.count(SalesLead.id)).where(
                        SalesLead.campaign_id == campaign_id,
                        SalesLead.suppressed.is_(False),
                        SalesLead.total_score >= min_score,
                    )
                )
            ).scalar_one()
            or 0
        )
        verified_contacts_count = int(
            (
                await session.execute(
                    select(func.count(LeadDecisionMaker.id))
                    .join(SalesLead, LeadDecisionMaker.lead_id == SalesLead.id)
                    .where(
                        SalesLead.campaign_id == campaign_id,
                        SalesLead.suppressed.is_(False),
                        LeadDecisionMaker.domain_anchored.is_(True),
                        LeadDecisionMaker.official_email != "",
                    )
                )
            ).scalar_one()
            or 0
        )

    settings_svc = AISalesSettingsService(session_factory)
    tenant_cfg = await settings_svc.get_settings(org_id, auth_service)
    secrets = await settings_svc.load_provider_secrets(org_id, auth_service)

    channel = str(wf_cfg.get("outreach_channel") or "email").strip().lower()
    crm_provider = str(wf_cfg.get("crm_provider") or "odoo19_enterprise").strip().lower()
    effective_dry_run = bool(tenant_cfg.get("email_dry_run", True)) or bool(wf_cfg.get("outreach_dry_run", True))

    checks: list[dict[str, Any]] = [
        _check_channel_readiness(channel=channel, dry_run=effective_dry_run, secrets=secrets),
        _check_crm_readiness(crm_provider=crm_provider, tenant_cfg=tenant_cfg, secrets=secrets),
    ]

    if channel == "email":
        sender = str(secrets.get("smtp_from_email") or tenant_cfg.get("company_profile", {}).get("domain") or "").strip()
        if sender:
            dns_rep = await audit_domain_health(sender, dns_lookup_fn=dns_lookup_fn)
            dns_score = int(dns_rep.get("score") or 0)
            dns_status = (
                "pass"
                if dns_score >= 75
                else ("blocker" if (not effective_dry_run and dns_score < 45) else "warning")
            )
            dns_detail = (
                f"{dns_rep.get('domain')} score={dns_score}% "
                f"(MX={dns_rep.get('mx_ok')}, SPF={dns_rep.get('spf_ok')}, DMARC={dns_rep.get('dmarc_ok')})"
            )
        else:
            dns_status = "blocker" if not effective_dry_run else "warning"
            dns_detail = "No sender email/domain configured"
        checks.append(
            {
                "code": "sender_dns",
                "label": "Sender DNS (MX/SPF/DMARC)",
                "status": dns_status,
                "weight": 20,
                "detail": dns_detail,
            }
        )

        pub_url = str((tenant_cfg.get("company_profile") or {}).get("public_base_url") or "").strip()
        pub_ok = _is_public_base_url(pub_url)
        checks.append(
            {
                "code": "public_unsubscribe_url",
                "label": "Public RFC 8058 Unsubscribe URL",
                "status": "pass" if pub_ok else ("blocker" if not effective_dry_run else "warning"),
                "weight": 15,
                "detail": pub_url if pub_ok else "public_base_url missing or local (required for live unsubscribe links)",
            }
        )

    checks.append(
        {
            "code": "rag_knowledge",
            "label": "Company Brain RAG Knowledge",
            "status": "pass" if rag_docs_count > 0 else "warning",
            "weight": 10,
            "detail": f"{rag_docs_count} indexed documents",
        }
    )

    cfg = get_settings()
    has_llm = bool(
        secrets.get("gemini_api_key")
        or (cfg.gemini_api_key and "change_me" not in cfg.gemini_api_key.lower())
        or os.environ.get("OPENAI_API_KEY")
        or os.environ.get("ANTHROPIC_API_KEY")
    )
    checks.append(
        {
            "code": "llm_key",
            "label": "AI Drafting LLM Key",
            "status": "pass" if has_llm else "warning",
            "weight": 10,
            "detail": "LLM provider key available" if has_llm else "No LLM API key (will use deterministic templates)",
        }
    )

    workers_ok = {"ai_sales:imap_poller", "ai_sales:sequence_drip"}.issubset(active_workers)
    checks.append(
        {
            "code": "scheduled_workers",
            "label": "Background Workers (IMAP + Sequence Drip)",
            "status": "pass" if workers_ok else "warning",
            "weight": 10,
            "detail": f"Active jobs: {', '.join(sorted(active_workers)) or 'none'}",
        }
    )

    checks.append(
        {
            "code": "qualified_leads",
            "label": "Qualified Campaign Leads",
            "status": "pass" if qualified_leads_count > 0 else "warning",
            "weight": 15,
            "detail": f"{qualified_leads_count} qualified leads ({verified_contacts_count} verified contacts)",
        }
    )

    total_weight = sum(int(c["weight"]) for c in checks) or 1
    earned = sum(
        int(c["weight"]) if c["status"] == "pass" else (int(c["weight"]) // 2 if c["status"] == "warning" else 0)
        for c in checks
    )
    score = round((earned / total_weight) * 100)
    blockers = [c for c in checks if c["status"] == "blocker"]
    warnings = [c for c in checks if c["status"] == "warning"]

    return {
        "campaign_id": str(campaign_id),
        "campaign_name": camp_name,
        "channel": channel,
        "crm_provider": crm_provider,
        "dry_run": effective_dry_run,
        "score": score,
        "ready_to_launch": len(blockers) == 0,
        "blockers": blockers,
        "warnings": warnings,
        "checks": checks,
    }


async def get_campaign_roi(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    org_id: UUID,
    campaign_id: UUID,
) -> dict[str, Any]:
    """Compute real database-backed funnel metrics, deliverability rates & LLM unit economics."""
    async with tenant_transaction(org_id, session_factory) as session:
        camp = (
            await session.execute(select(SalesCampaign).where(SalesCampaign.id == campaign_id))
        ).scalar_one_or_none()
        if camp is None:
            raise AppError("ai_sales.campaign_not_found", status_code=404)
        camp_name = camp.name
        wf_cfg = {**DEFAULT_WORKFLOW_CONFIG, **dict(camp.workflow_config_json or {})}
        min_score = int(wf_cfg.get("min_score_threshold") or 40)

        leads = (
            await session.execute(select(SalesLead).where(SalesLead.campaign_id == campaign_id))
        ).scalars().all()
        lead_ids = [lead.id for lead in leads]

        runs = (
            await session.execute(select(SalesWorkflowRun).where(SalesWorkflowRun.campaign_id == campaign_id))
        ).scalars().all()

        msgs: list[OutreachMessage] = []
        if lead_ids:
            msgs = list(
                (
                    await session.execute(
                        select(OutreachMessage).where(OutreachMessage.lead_id.in_(lead_ids))
                    )
                ).scalars().all()
            )

    discovered = len(leads)
    qualified = sum(1 for lead in leads if not lead.suppressed and int(lead.total_score or 0) >= min_score)
    pending_approval = sum(1 for lead in leads if lead.approval_status == "pending")
    approved = sum(1 for lead in leads if lead.approval_status == "approved")
    handed_off = sum(1 for lead in leads if lead.stage == "handed_off")
    crm_pushed = sum(1 for lead in leads if bool((lead.odoo_lead_id or "").strip()))
    unsubscribed = sum(1 for lead in leads if lead.suppressed)
    expected_pipeline_value = sum(
        int(lead.expected_revenue or 0) for lead in leads if not lead.suppressed and lead.stage != "disqualified"
    )

    sent_live = sum(1 for m in msgs if m.direction == "outbound" and m.status == "sent")
    dry_run = sum(1 for m in msgs if m.direction == "outbound" and m.status == "dry_run_logged")
    queued_human = sum(1 for m in msgs if m.direction == "outbound" and m.status == "queued_for_human_send")
    replied = sum(1 for m in msgs if m.direction == "inbound" and m.status == "replied")
    positive_replies = sum(
        1 for m in msgs if m.direction == "inbound" and "positive_interest" in str(m.subject or "").lower()
    )
    bounces = sum(1 for m in msgs if m.status == "bounced")

    total_outbound = sent_live + dry_run + queued_human
    reply_rate_pct = round((replied / total_outbound) * 100, 1) if total_outbound > 0 else 0.0
    positive_reply_rate_pct = round((positive_replies / total_outbound) * 100, 1) if total_outbound > 0 else 0.0
    bounce_rate_pct = round((bounces / total_outbound) * 100, 1) if total_outbound > 0 else 0.0

    msg_tokens = sum(int(m.llm_tokens_used or 0) for m in msgs)
    msg_cost = sum(float(m.estimated_cost_usd or 0.0) for m in msgs)
    run_tokens = sum(int(r.llm_tokens_used or 0) for r in runs)
    run_cost = sum(float(r.estimated_cost_usd or 0.0) for r in runs)
    llm_tokens_used = max(msg_tokens, run_tokens)
    estimated_cost_usd = round(max(msg_cost, run_cost), 6)
    cost_per_qualified = round(estimated_cost_usd / qualified, 6) if qualified > 0 else 0.0

    return {
        "campaign_id": str(campaign_id),
        "campaign_name": camp_name,
        "channel": str(wf_cfg.get("outreach_channel") or "email"),
        "crm_provider": str(wf_cfg.get("crm_provider") or "odoo19_enterprise"),
        "runs_count": len(runs),
        "discovered": discovered,
        "skipped_duplicates": sum(int(r.skipped_duplicates or 0) for r in runs),
        "qualified": qualified,
        "pending_approval": pending_approval,
        "approved": approved,
        "sent_live": sent_live,
        "dry_run": dry_run,
        "queued_for_human_send": queued_human,
        "replied": replied,
        "positive_replies": positive_replies,
        "bounces": bounces,
        "unsubscribed": unsubscribed,
        "handed_off": handed_off,
        "crm_pushed": crm_pushed,
        "expected_pipeline_value": expected_pipeline_value,
        "reply_rate_pct": reply_rate_pct,
        "positive_reply_rate_pct": positive_reply_rate_pct,
        "bounce_rate_pct": bounce_rate_pct,
        "llm_tokens_used": llm_tokens_used,
        "estimated_cost_usd": estimated_cost_usd,
        "cost_per_qualified_lead_usd": cost_per_qualified,
    }


__all__ = ["get_campaign_roi", "run_campaign_preflight"]
