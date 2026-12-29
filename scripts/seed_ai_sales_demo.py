"""Idempotent rich end-to-end AI Sales demo seeder for side-by-side workflow comparison."""

from __future__ import annotations

import asyncio
import os
from uuid import UUID

from sqlalchemy import select

from framework.ai.runtime import DurableAgentRuntime
from framework.kernel.context import OrgContext
from framework.kernel.events import EventBus
from framework.runtime.chatter import ChatterService
from framework.runtime.config import Settings
from framework.runtime.db import make_async_engine, make_session_factory, tenant_transaction
from framework.security.models import Organization, User
from framework.runtime.sequences import SequenceService
from modules.ai_sales.models import SalesCampaign, SalesLead, SalesSequence, SalesWorkflowRun
from modules.ai_sales.service import AISalesService
from modules.ai_sales.studio_service import AISalesStudioService

DEMO_LEADS: tuple[dict[str, object], ...] = (
    {
        "company_name": "الرواد للمقاولات المتكاملة",
        "domain": "alrowad-contracting.eg",
        "sector": "construction",
        "country": "EG",
        "city": "New Cairo",
        "estimated_employees": 210,
        "branch_count": 3,
        "current_erp": "Excel / Manual",
        "source_provider": "osm_overpass",
        "source_url": "https://alrowad-contracting.eg/careers",
        "signal_text": "مطلوب محاسب مقاولات و Cost Controller لمشروع جديد في العاصمة الإدارية ومستخلصات مقاولي الباطن — نبحث عن ERP",
        "notes": "شركة مقاولات فئة أولى تنفذ 3 مشروعات بالعاصمة الإدارية والتجمع الخامس.",
        "dms": [
            ("م. هشام عبد الرحمن", "Managing Director", "hisham@alrowad-contracting.eg", "alrowad-contracting.eg", ""),
            ("أ. ياسمين طارق", "CFO", "yasmin@alrowad-contracting.eg", "alrowad-contracting.eg", ""),
        ],
        "action": "handoff_odoo",
    },
    {
        "company_name": "الأهرام للتشييد والبنية التحتية",
        "domain": "ahram-infra.eg",
        "sector": "construction",
        "country": "EG",
        "city": "Giza",
        "estimated_employees": 340,
        "branch_count": 4,
        "current_erp": "Legacy Local Accounting",
        "source_provider": "mena_portals",
        "source_url": "https://ahram-infra.eg/news/new-tender",
        "signal_text": "ترسية مناقصة بنية تحتية وافتتاح فرع جديد — نبحث عن ERP متكامل بدل الاكسل ومستخلصات المقاولات",
        "notes": "تبحث عن ربط المستخلصات ومراكز التكلفة والفاتورة الإلكترونية المصرية.",
        "dms": [
            ("أ. عمر الشاذلي", "CFO", "omar.elshazly@ahram-infra.eg", "ahram-infra.eg", ""),
            ("John Smith (Wrong Country Test)", "CEO", "john@unrelated-uk.co.uk", "unrelated-uk.co.uk", "https://uk.linkedin.com/in/johnsmith"),
        ],
        "action": "reply_hitl_pricing",
    },
    {
        "company_name": "مجموعة مدن الخليج للمقاولات",
        "domain": "gulfcities-build.sa",
        "sector": "construction",
        "country": "SA",
        "city": "Riyadh",
        "estimated_employees": 165,
        "branch_count": 2,
        "current_erp": "Excel",
        "source_provider": "brave",
        "source_url": "https://gulfcities-build.sa/projects",
        "signal_text": "توسع ومشروع جديد بالرياض وتوظيف مدير مشروعات ومحاسب مقاولات",
        "notes": "مشروع بنية تحتية جديد في شمال الرياض وتتطلب دعم ZATCA Phase 2.",
        "dms": [
            ("م. فهد القحطاني", "Operations Manager", "fahad@gulfcities-build.sa", "gulfcities-build.sa", ""),
        ],
        "action": "reply_interested",
    },
    {
        "company_name": "دار العمران للتطوير العقاري",
        "domain": "dar-alomran.eg",
        "sector": "real_estate",
        "country": "EG",
        "city": "New Cairo",
        "estimated_employees": 130,
        "branch_count": 2,
        "current_erp": "Excel & QuickBooks",
        "source_provider": "serper",
        "source_url": "https://dar-alomran.eg/launches",
        "signal_text": "إطلاق مشروع سكني جديد في التجمع الخامس — نحتاج برنامج إدارة أقساط وشيكات عملاء",
        "notes": "أكثر من 900 وحدة تحت التسليم وإدارة الشيكات حالياً عبر ملفات Excel.",
        "dms": [
            ("أ. سارة المنصور", "CFO", "sara@dar-alomran.eg", "dar-alomran.eg", ""),
        ],
        "action": "outreach_only",
    },
    {
        "company_name": "ركائز نجد للتطوير العقاري",
        "domain": "rakaiz-najd.sa",
        "sector": "real_estate",
        "country": "SA",
        "city": "Jeddah",
        "estimated_employees": 220,
        "branch_count": 3,
        "current_erp": "Legacy ERP",
        "source_provider": "osm_overpass",
        "source_url": "https://rakaiz-najd.sa/about",
        "signal_text": "توسع في جدة والرياض ومطلوب مدير تقنية معلومات ERP عقاري",
        "notes": "مهتمون بدمج المبيعات العقارية مع المحاسبة والمقاولات.",
        "dms": [
            ("م. عبد الله السبيعي", "IT Manager", "abdullah@rakaiz-najd.sa", "rakaiz-najd.sa", ""),
        ],
        "action": "scored_only",
    },
    {
        "company_name": "النيل السريع لتأجير السيارات والأساطيل",
        "domain": "nilefleet-rent.eg",
        "sector": "car_rental",
        "country": "EG",
        "city": "Cairo",
        "estimated_employees": 95,
        "branch_count": 4,
        "current_erp": "Excel / Manual",
        "source_provider": "osm_overpass",
        "source_url": "https://nilefleet-rent.eg",
        "signal_text": "توسع أسطول السيارات للشركات والمطارات ومطلوب محاسب تكاليف صيانة",
        "notes": "أسطول 450 سيارة بدون ربط آلي بين عقود التأجير والصيانة الدورية.",
        "dms": [
            ("أ. كريم عبد العزيز", "Operations Manager", "karim@nilefleet-rent.eg", "nilefleet-rent.eg", ""),
        ],
        "action": "outreach_only",
    },
    {
        "company_name": "الدلتا للأعمال الكهروميكانيكية",
        "domain": "delta-mep.eg",
        "sector": "construction",
        "country": "EG",
        "city": "Alexandria",
        "estimated_employees": 115,
        "branch_count": 2,
        "current_erp": "Excel",
        "source_provider": "mena_portals",
        "source_url": "https://delta-mep.eg/tenders",
        "signal_text": "ترسية مناقصة أعمال كهروميكانيكية ومطلوب Cost Controller",
        "notes": "طلبت إيقاف التواصل — مثال عملي لحماية PDPL التلقائية.",
        "dms": [
            ("م. طارق النجار", "CEO", "tarek@delta-mep.eg", "delta-mep.eg", ""),
        ],
        "action": "reply_opt_out",
    },
    {
        "company_name": "إعمار الشرق للمقاولات العامة",
        "domain": "emaar-sharq.sa",
        "sector": "construction",
        "country": "SA",
        "city": "Dammam",
        "estimated_employees": 280,
        "branch_count": 3,
        "current_erp": "Excel / Legacy",
        "source_provider": "brave",
        "source_url": "https://emaar-sharq.sa",
        "signal_text": "افتتاح فرع بالدمام وتوظيف محاسب مقاولات ومهندس حصر كميات",
        "notes": "تم تأهيلها وتسليمها للمندوب بنجاح.",
        "dms": [
            ("م. خالد الحربي", "CEO", "khaled@emaar-sharq.sa", "emaar-sharq.sa", ""),
        ],
        "action": "handoff_only",
    },
)


async def seed() -> None:
    db_url = os.environ.get(
        "DATABASE_URL",
        "postgresql+psycopg://ai_first_dev_user:ai_first_dev_pw@127.0.0.1:5432/ai_first_platform_dev",
    )
    settings = Settings(app_env="development", database_url=db_url, _env_file=None)
    engine = make_async_engine(cfg=settings)
    sf = make_session_factory(engine)
    bus = EventBus()
    chatter = ChatterService(sf)
    seq_svc = SequenceService(sf)
    runtime = DurableAgentRuntime(sf)

    async with sf() as session:
        org = (await session.execute(select(Organization).where(Organization.slug == "demo"))).scalar_one()
        admin = (await session.execute(select(User).where(User.email == "admin@demo.local"))).scalar_one()
        org_id: UUID = org.id
        admin_id: UUID = admin.id

    actor = OrgContext(
        org_id=org_id,
        user_id=admin_id,
        role="tenant_admin",
        is_superadmin=True,
        permissions=frozenset({"*:*"}),
    )
    base = AISalesService(sf, event_bus=bus, chatter=chatter, sequences=seq_svc, agent_runtime=runtime)
    studio = AISalesStudioService(sf, event_bus=bus, chatter=chatter, sequences=seq_svc, agent_runtime=runtime)

    # 1. Seed 3 Arabic vertical + lookalike campaigns if missing
    existing_camps = await studio.list_campaigns_enriched(org_id)
    camp_by_sector: dict[str, UUID] = {c["sector"]: UUID(c["id"]) for c in existing_camps}
    if "construction" not in camp_by_sector:
        c1 = await studio.create_campaign_from_template(actor=actor, template_id="construction_eg_odoo")
        camp_by_sector["construction"] = UUID(c1["id"])
    if "real_estate" not in camp_by_sector:
        c2 = await studio.create_campaign_from_template(actor=actor, template_id="real_estate_eg_sa")
        camp_by_sector["real_estate"] = UUID(c2["id"])
    if "car_rental" not in camp_by_sector:
        c3 = await studio.create_campaign_from_template(actor=actor, template_id="car_rental_sandbox")
        camp_by_sector["car_rental"] = UUID(c3["id"])

    # 2. Seed all 8 realistic leads across every pipeline stage (idempotent by domain)
    existing_leads = await base.list_leads(org_id, actor=actor)
    existing_domains = {str(l["domain"]).lower(): UUID(l["id"]) for l in existing_leads}

    for item in DEMO_LEADS:
        domain = str(item["domain"]).lower()
        if domain in existing_domains:
            continue
        sector = str(item["sector"])
        lead = await base.create_lead(
            actor=actor,
            campaign_id=camp_by_sector.get(sector),
            company_name=str(item["company_name"]),
            domain=domain,
            sector=sector,
            country=str(item["country"]),
            city=str(item["city"]),
            estimated_employees=int(item["estimated_employees"]),  # type: ignore[arg-type]
            branch_count=int(item["branch_count"]),  # type: ignore[arg-type]
            current_erp=str(item["current_erp"]),
            source_provider=str(item["source_provider"]),
            source_url=str(item["source_url"]),
            signal_text=str(item["signal_text"]),
            notes=str(item["notes"]),
            owner_id=admin_id,
        )
        lead_id = UUID(lead["id"])
        for full_name, title, email, emp_dom, li_url in item["dms"]:  # type: ignore[attr-defined]
            await base.add_decision_maker(
                actor=actor,
                lead_id=lead_id,
                full_name=full_name,
                job_title=title,
                official_email=email,
                employer_raw=str(item["company_name"]),
                employer_domain=emp_dom,
                linkedin_url=li_url,
            )

        act = str(item["action"])
        if act in {"outreach_only", "reply_interested", "reply_hitl_pricing", "reply_opt_out", "handoff_odoo", "handoff_only"}:
            await base.send_outreach(actor=actor, lead_id=lead_id, channel="email")
        if act == "reply_interested":
            await base.process_inbound_reply(
                actor=actor,
                lead_id=lead_id,
                channel="email",
                body="مرحباً، نحن مهتمون جداً بترتيب اجتماع تعريفي هذا الأسبوع لعرض نظام المستخلصات في Odoo 19.",
            )
        elif act == "reply_hitl_pricing":
            await base.process_inbound_reply(
                actor=actor,
                lead_id=lead_id,
                channel="email",
                body="ممكن عرض سعر رسمي وخصم خاص على رخص Odoo 19 وعقد التنفيذ لعدد 4 فروع؟",
            )
        elif act == "reply_opt_out":
            await base.process_inbound_reply(
                actor=actor,
                lead_id=lead_id,
                channel="email",
                body="يرجى إلغاء الاشتراك وعدم التواصل معنا مستقبلاً.",
            )
        elif act == "handoff_only":
            await base.handoff_to_human(actor=actor, lead_id=lead_id, owner_id=admin_id)
        elif act == "handoff_odoo":
            await base.handoff_to_human(actor=actor, lead_id=lead_id, owner_id=admin_id)
            async with tenant_transaction(org_id, sf) as session:
                rec = (await session.execute(select(SalesLead).where(SalesLead.id == lead_id))).scalar_one()
                rec.odoo_lead_id = "ODOO-CRM-19042"

    # 3. Seed Lookalike campaign if none yet
    async with tenant_transaction(org_id, sf) as session:
        has_lookalike = (
            await session.execute(select(SalesCampaign).where(SalesCampaign.is_lookalike.is_(True)))
        ).scalar_one_or_none()
    if has_lookalike is None:
        await studio.create_lookalike_campaign(actor=actor)

    # 4. Seed 2 Forensic 8-Stage Workflow Runs if none yet
    runs = await studio.list_workflow_runs(org_id)
    if not runs:
        async with tenant_transaction(org_id, sf) as session:
            session.add(
                SalesWorkflowRun(
                    org_id=org_id,
                    campaign_id=camp_by_sector["construction"],
                    campaign_name="شركات المقاولات — مصر (Odoo 19 المستخلصات)",
                    trigger_type="manual",
                    autonomy_mode="copilot",
                    status="waiting_human",
                    current_stage=6,
                    discovered_count=5,
                    qualified_count=4,
                    providers_used_json=["osm_overpass", "mena_portals", "brave"],
                    steps_json=[
                        {"stage_number": 1, "key": "icp_queries", "icon": "ti-target-arrow", "status": "completed", "items_in": 4, "items_out": 4},
                        {"stage_number": 2, "key": "discovery", "icon": "ti-world-search", "status": "completed", "items_in": 12, "items_out": 5},
                        {"stage_number": 3, "key": "profiling", "icon": "ti-browser-check", "status": "completed", "items_in": 5, "items_out": 5},
                        {"stage_number": 4, "key": "enrich_verify", "icon": "ti-user-check", "status": "completed", "items_in": 7, "items_out": 5},
                        {"stage_number": 5, "key": "ai_scoring", "icon": "ti-brain", "status": "completed", "items_in": 5, "items_out": 4},
                        {"stage_number": 6, "key": "hitl_gate", "icon": "ti-shield-check", "status": "waiting_human", "items_in": 4, "items_out": 3},
                        {"stage_number": 7, "key": "outreach_prep", "icon": "ti-mail-spark", "status": "pending", "items_in": 0, "items_out": 0},
                        {"stage_number": 8, "key": "crm_handover", "icon": "ti-building-skyscraper", "status": "pending", "items_in": 0, "items_out": 0},
                    ],
                    events_json=[
                        {"stage": 1, "message": "Generated 4 ICP Arabic queries for construction (EG)"},
                        {"stage": 2, "message": "Discovered 5 verified companies via osm_overpass + mena_portals + brave"},
                        {"stage": 4, "message": "Entity Resolution anchored 5 CFO/CEO contacts & rejected 1 wrong-country mismatch"},
                        {"stage": 6, "message": "Copilot Autonomy Gate paused for human approval on pricing/discount inquiry"},
                    ],
                )
            )
            session.add(
                SalesWorkflowRun(
                    org_id=org_id,
                    campaign_id=camp_by_sector["car_rental"],
                    campaign_name="تأجير السيارات والأساطيل — معاينة سريعة 1→8",
                    trigger_type="manual",
                    autonomy_mode="sandbox",
                    status="completed",
                    current_stage=8,
                    discovered_count=3,
                    qualified_count=3,
                    providers_used_json=["osm_overpass", "mena_portals"],
                    steps_json=[
                        {"stage_number": i, "key": f"stage_{i}", "icon": "ti-circle-check", "status": "completed", "items_in": 3, "items_out": 3}
                        for i in range(1, 9)
                    ],
                    events_json=[
                        {"stage": 1, "message": "Sandbox 1->8 preview run started for car_rental (EG/SA)"},
                        {"stage": 8, "message": "Completed all 8 stages automatically with PDPL Linter passing 100%"},
                    ],
                )
            )

    # 5. Seed 2 Multi-Step Follow-up Sequences if none yet
    existing_seqs = await studio.list_sequences(org_id)
    if not existing_seqs:
        s1 = await studio.create_sequence(
            actor=actor,
            name="متابعة شركات المقاولات — 3 لمسات (اليوم 0 / 3 / 7)",
            channel="email",
            campaign_id=camp_by_sector["construction"],
        )
        await studio.enroll_qualified_in_sequence(actor=actor, sequence_id=UUID(s1["id"]))
        s2 = await studio.create_sequence(
            actor=actor,
            name="متابعة المطورين العقاريين — LinkedIn Assisted",
            channel="linkedin",
            campaign_id=camp_by_sector["real_estate"],
        )
        await studio.enroll_qualified_in_sequence(actor=actor, sequence_id=UUID(s2["id"]))

    summary = await studio.get_studio_summary(org_id)
    print("AI Sales Rich Demo Seeded:", summary)


if __name__ == "__main__":
    asyncio.run(seed())
