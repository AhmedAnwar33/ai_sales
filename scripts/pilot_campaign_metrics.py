"""Commercial Pilot Campaign Scorecard — real PostgreSQL telemetry for `modules/ai_sales`.

Usage:
    .venv/bin/python scripts/pilot_campaign_metrics.py [--org-slug demo]
"""

from __future__ import annotations

import argparse
import asyncio
from typing import Any
from uuid import UUID

from sqlalchemy import func, select

from framework.ai.models import AgentRun
from framework.runtime.config import Settings, get_settings
from framework.runtime.db import (
    make_async_engine,
    make_session_factory,
    tenant_transaction,
    unscoped_transaction,
)
from framework.security.models import Organization
from modules.ai_sales.models import (
    OutreachMessage,
    SalesCampaign,
    SalesLead,
    SalesPDPLRecord,
    SalesWorkflowRun,
)


async def collect_pilot_metrics(cfg: Settings, *, org_slug: str | None = None) -> list[dict[str, Any]]:
    engine = make_async_engine(cfg=cfg)
    sf = make_session_factory(engine)
    results: list[dict[str, Any]] = []
    try:
        async with unscoped_transaction(sf) as session:
            stmt = select(Organization.id, Organization.slug, Organization.name).where(Organization.is_active.is_(True))
            if org_slug:
                stmt = stmt.where(Organization.slug == org_slug.strip().lower())
            orgs = list((await session.execute(stmt.order_by(Organization.slug.asc()))).all())

        for org_id, slug, name in orgs:
            results.append(await _collect_single_org(sf, org_id=org_id, slug=slug, name=name))
    finally:
        await engine.dispose()
    return results


async def _collect_single_org(sf: Any, *, org_id: UUID, slug: str, name: str) -> dict[str, Any]:
    async with tenant_transaction(org_id, sf) as session:
        campaigns = int((await session.execute(select(func.count(SalesCampaign.id)))).scalar_one() or 0)
        runs = int((await session.execute(select(func.count(SalesWorkflowRun.id)))).scalar_one() or 0)
        leads = (await session.execute(select(SalesLead))).scalars().all()
        msgs = (await session.execute(select(OutreachMessage))).scalars().all()
        pdpl_suppressed = int(
            (
                await session.execute(
                    select(func.count(SalesPDPLRecord.id)).where(SalesPDPLRecord.status == "suppressed")
                )
            ).scalar_one()
            or 0
        )
        agent_runs = int((await session.execute(select(func.count(AgentRun.id)))).scalar_one() or 0)

    total_leads = len(leads)
    qualified = [lead for lead in leads if lead.total_score >= 40 and not lead.suppressed]
    hot = [lead for lead in leads if lead.temperature == "hot"]
    handed_off = [lead for lead in leads if lead.stage == "handed_off"]
    odoo_pushed = [lead for lead in leads if bool(lead.odoo_lead_id)]
    avg_score = round(sum(lead.total_score for lead in leads) / total_leads, 1) if total_leads else 0.0

    outbound = [m for m in msgs if m.direction == "outbound"]
    outbound_sent = [m for m in outbound if m.status == "sent"]
    outbound_dry = [m for m in outbound if m.status == "dry_run_logged"]
    inbound_replied = [m for m in msgs if m.direction == "inbound" and m.status == "replied"]
    inbound_bounced = [m for m in msgs if m.direction == "inbound" and m.status == "bounced"]

    denom = len(outbound_sent) + len(outbound_dry)
    reply_rate_pct = round((len(inbound_replied) / denom) * 100.0, 2) if denom else 0.0
    bounce_rate_pct = round((len(inbound_bounced) / denom) * 100.0, 2) if denom else 0.0
    qual_rate_pct = round((len(qualified) / total_leads) * 100.0, 2) if total_leads else 0.0

    return {
        "org_slug": slug,
        "org_name": name,
        "campaigns": campaigns,
        "workflow_runs": runs,
        "total_leads": total_leads,
        "qualified_leads": len(qualified),
        "qualification_rate_pct": qual_rate_pct,
        "hot_leads": len(hot),
        "avg_score": avg_score,
        "outbound_sent_live": len(outbound_sent),
        "outbound_dry_run": len(outbound_dry),
        "inbound_replies": len(inbound_replied),
        "reply_rate_pct": reply_rate_pct,
        "bounces": len(inbound_bounced),
        "bounce_rate_pct": bounce_rate_pct,
        "pdpl_suppressed": pdpl_suppressed,
        "handed_off": len(handed_off),
        "odoo_pushed": len(odoo_pushed),
        "agent_runs": agent_runs,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Print real AI Sales commercial pilot metrics per tenant.")
    parser.add_argument("--org-slug", default=None, help="Filter to a single organization slug")
    args = parser.parse_args()
    rows = asyncio.run(collect_pilot_metrics(get_settings(), org_slug=args.org_slug))
    if not rows:
        print("No active organizations found.")
        return 0
    for r in rows:
        print(
            f"[{r['org_slug']}] {r['org_name']} | campaigns={r['campaigns']} runs={r['workflow_runs']} | "
            f"leads={r['total_leads']} qualified={r['qualified_leads']} ({r['qualification_rate_pct']}%) "
            f"hot={r['hot_leads']} avg_score={r['avg_score']} | "
            f"sent_live={r['outbound_sent_live']} dry_run={r['outbound_dry_run']} "
            f"replies={r['inbound_replies']} ({r['reply_rate_pct']}%) "
            f"bounces={r['bounces']} ({r['bounce_rate_pct']}%) | "
            f"pdpl_suppressed={r['pdpl_suppressed']} handed_off={r['handed_off']} odoo={r['odoo_pushed']}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
