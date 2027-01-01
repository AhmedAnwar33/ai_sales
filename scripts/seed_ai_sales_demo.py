"""Idempotent rich end-to-end AI Sales & Platform demo seeder (honors `aifw.conf` & env)."""

from __future__ import annotations

import asyncio
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from framework.ai.automation import AutomationEngine, SchedulerService
from framework.ai.models import AgentRun, RagDocument
from framework.ai.rag import HybridRAGService
from framework.ai.runtime import DurableAgentRuntime
from framework.kernel.context import OrgContext
from framework.kernel.events import EventBus
from framework.runtime.chatter import ChatterService
from framework.runtime.config import Settings, get_settings
from framework.runtime.db import (
    make_async_engine,
    make_session_factory,
    tenant_transaction,
    unscoped_transaction,
)
from framework.runtime.notifications import NotificationService
from framework.runtime.sequences import SequenceService
from framework.security.models import Membership, Organization, User
from framework.security.passwords import hash_password
from framework.security.service import AuthService
from modules.ai_sales.models import SalesCampaign, SalesLead, SalesWorkflowRun
from modules.ai_sales.service import AISalesService
from modules.ai_sales.settings_service import AISalesSettingsService
from modules.ai_sales.studio_service import AISalesStudioService
from modules.ai_sales.workers import AISalesCampaignSchedulerBridge
from modules.contacts_demo.models import Contact, ContactActivity, ContactTag, ContactTagRel

DEMO_USERS: tuple[tuple[str, str, str, str], ...] = (
    ("admin@demo.local", "مدير النظام — Demo Admin", "Admin#2026", "tenant_admin"),
    ("manager@demo.local", "مدير المبيعات — Demo Manager", "Manager#2026", "manager"),
    ("member@demo.local", "مندوب المبيعات — Demo Member", "Member#2026", "member"),
    ("viewer@demo.local", "مراجع القراءة فقط — Demo Viewer", "Viewer#2026", "viewer"),
)

DEMO_RAG_DOCS: tuple[dict[str, Any], ...] = (
    {
        "title": "ملف تعريفي — حلول Odoo 19 للمقاولات والمستخلصات (مصر والسعودية)",
        "source_uri": "kb://odoo19-construction-mena",
        "allowed_roles": ["viewer", "member", "manager", "tenant_admin"],
        "content": (
            "نقدم منظومة Odoo 19 المتكاملة لشركات المقاولات والتطوير العقاري في مصر والسعودية: "
            "إدارة مستخلصات المالك ومقاولي الباطن، مراكز التكلفة وحصر الكميات BOQ، "
            "ربط تلقائي مع الفاتورة الإلكترونية المصرية ETA وهيئة الزكاة والضريبة ZATCA Phase 2، "
            "وتخفيض إغلاق المستخلص الشهري من 12 يوماً إلى 48 ساعة مع لوحات ربحية فورية للمشروعات."
        ),
    },
    {
        "title": "سياسة التسعير وباقات التنفيذ المعتمدة (للمديرين فقط)",
        "source_uri": "kb://pricing-packages-2026",
        "allowed_roles": ["manager", "tenant_admin"],
        "content": (
            "باقة النمو للمقاولات (حتى 25 مستخدماً): تبدأ من 18,000 دولار تنفيذ + اشتراكات Odoo 19. "
            "باقة المؤسسات متعددة الفروع (50+ مستخدماً): تتطلب موافقة مدير المبيعات عبر بوابة HITL "
            "قبل إرسال أي خصم يتجاوز 10% أو تعديل شروط الدفع."
        ),
    },
    {
        "title": "دليل الامتثال لنظام حماية البيانات الشخصية PDPL (مصر والسعودية)",
        "source_uri": "kb://pdpl-compliance-guide",
        "allowed_roles": ["viewer", "member", "manager", "tenant_admin"],
        "content": (
            "يُحظر تماماً التواصل عبر البريد الشخصي أو الأرقام الخاصة دون موافقة صريحة (Opt-In). "
            "يجب أن تتضمن كل رسالة بريد B2B خيار إلغاء الاشتراك الفوري، وتُسجل أي حالة إلغاء "
            "أو ارتداد صلب تلقائياً في سجل PDPL لمنع أي مراسلة مستقبلية."
        ),
    },
)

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


async def _ensure_demo_orgs_and_users(
    sf: async_sessionmaker[AsyncSession],
    auth: AuthService,
    *,
    org_slug: str = "demo",
) -> tuple[UUID, UUID]:
    """Idempotently ensure `demo` & `branch-riyadh` organizations and 4 RBAC demo users exist."""
    async with unscoped_transaction(sf) as session:
        org = (await session.execute(select(Organization).where(Organization.slug == org_slug))).scalar_one_or_none()

    if org is None:
        await auth.bootstrap_organization(
            org_slug=org_slug,
            org_name="شركة النيل الذكية للتقنية",
            admin_email="admin@demo.local",
            admin_name="مدير النظام — Demo Admin",
            admin_password="Admin#2026",
            default_locale="ar",
        )

    async with unscoped_transaction(sf) as session:
        org = (await session.execute(select(Organization).where(Organization.slug == org_slug))).scalar_one()
        org_id: UUID = org.id

        # Ensure secondary branch org for multi-tenant RLS demonstrations
        riyadh = (
            await session.execute(select(Organization).where(Organization.slug == "branch-riyadh"))
        ).scalar_one_or_none()
        if riyadh is None:
            riyadh = Organization(slug="branch-riyadh", name="فرع الرياض للتقنية", default_locale="ar")
            session.add(riyadh)
            await session.flush()

        admin_id: UUID | None = None
        for email, full_name, password, role in DEMO_USERS:
            user = (await session.execute(select(User).where(User.email == email))).scalar_one_or_none()
            if user is None:
                user = User(
                    email=email,
                    full_name=full_name,
                    password_hash=hash_password(password),
                    locale="ar",
                    is_superadmin=(role == "tenant_admin"),
                )
                session.add(user)
                await session.flush()
            if email == "admin@demo.local":
                admin_id = user.id

            mem = (
                await session.execute(
                    select(Membership).where(Membership.user_id == user.id, Membership.org_id == org_id)
                )
            ).scalar_one_or_none()
            if mem is None:
                session.add(Membership(user_id=user.id, org_id=org_id, role=role))

            if email in {"admin@demo.local", "manager@demo.local"}:
                r_role = "manager" if email == "admin@demo.local" else "viewer"
                r_mem = (
                    await session.execute(
                        select(Membership).where(Membership.user_id == user.id, Membership.org_id == riyadh.id)
                    )
                ).scalar_one_or_none()
                if r_mem is None:
                    session.add(Membership(user_id=user.id, org_id=riyadh.id, role=r_role))

    async with tenant_transaction(org_id, sf) as session:
        await auth.rbac.seed_default_permissions(session, org_id)
    async with tenant_transaction(riyadh.id, sf) as session:
        await auth.rbac.seed_default_permissions(session, riyadh.id)

    assert admin_id is not None
    return org_id, admin_id


async def _seed_leads_and_actions(
    *,
    sf: async_sessionmaker[AsyncSession],
    base: AISalesService,
    actor: OrgContext,
    camp_by_sector: dict[str, UUID],
    admin_id: UUID,
) -> None:
    existing_leads = await base.list_leads(actor.org_id, actor=actor)
    existing_domains = {str(lead["domain"]).lower(): UUID(lead["id"]) for lead in existing_leads}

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

        await _apply_demo_lead_action(
            sf=sf,
            base=base,
            actor=actor,
            lead_id=lead_id,
            action=str(item["action"]),
            admin_id=admin_id,
        )


async def _apply_demo_lead_action(
    *,
    sf: async_sessionmaker[AsyncSession],
    base: AISalesService,
    actor: OrgContext,
    lead_id: UUID,
    action: str,
    admin_id: UUID,
) -> None:
    if action in {"outreach_only", "reply_interested", "reply_hitl_pricing", "reply_opt_out", "handoff_odoo", "handoff_only"}:
        await base.send_outreach(actor=actor, lead_id=lead_id, channel="email")
    if action == "reply_interested":
        await base.process_inbound_reply(
            actor=actor,
            lead_id=lead_id,
            channel="email",
            body="مرحباً، نحن مهتمون جداً بترتيب اجتماع تعريفي هذا الأسبوع لعرض نظام المستخلصات في Odoo 19.",
        )
    elif action == "reply_hitl_pricing":
        await base.process_inbound_reply(
            actor=actor,
            lead_id=lead_id,
            channel="email",
            body="ممكن عرض سعر رسمي وخصم خاص على رخص Odoo 19 وعقد التنفيذ لعدد 4 فروع؟",
        )
    elif action == "reply_opt_out":
        await base.process_inbound_reply(
            actor=actor,
            lead_id=lead_id,
            channel="email",
            body="يرجى إلغاء الاشتراك وعدم التواصل معنا مستقبلاً.",
        )
    elif action == "handoff_only":
        await base.handoff_to_human(actor=actor, lead_id=lead_id, owner_id=admin_id)
    elif action == "handoff_odoo":
        await base.handoff_to_human(actor=actor, lead_id=lead_id, owner_id=admin_id)
        async with tenant_transaction(actor.org_id, sf) as session:
            rec = (await session.execute(select(SalesLead).where(SalesLead.id == lead_id))).scalar_one()
            rec.odoo_lead_id = "ODOO-CRM-19042"


async def _seed_workflow_runs(
    sf: async_sessionmaker[AsyncSession],
    studio: AISalesStudioService,
    *,
    org_id: UUID,
    camp_by_sector: dict[str, UUID],
) -> None:
    runs = await studio.list_workflow_runs(org_id)
    if runs:
        return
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


DEMO_CONTACTS: tuple[dict[str, Any], ...] = (
    {
        "full_name": "م. هشام عبد الرحمن",
        "email": "hisham@alrowad-contracting.eg",
        "phone": "+201001234561",
        "company": "الرواد للمقاولات المتكاملة",
        "stage": "customer",
        "notes": "عميل Odoo 19 Enterprise للمستخلصات ومراكز التكلفة.",
        "tags": ["VIP", "مقاولات"],
        "activity": ("meeting", "عرض نظام مستخلصات مقاولي الباطن"),
    },
    {
        "full_name": "أ. عمر الشاذلي",
        "email": "omar.elshazly@ahram-infra.eg",
        "phone": "+201009876542",
        "company": "الأهرام للتشييد والبنية التحتية",
        "stage": "qualified",
        "notes": "ينتظر عرض سعر رسمي لـ 4 فروع وربط ETA.",
        "tags": ["مقاولات", "Enterprise"],
        "activity": ("quote", "إرسال عرض سعر 4 فروع بعد موافقة HITL"),
    },
    {
        "full_name": "م. فهد القحطاني",
        "email": "fahad@gulfcities-build.sa",
        "phone": "+966501112233",
        "company": "مجموعة مدن الخليج للمقاولات",
        "stage": "qualified",
        "notes": "مهتم بدمج ZATCA Phase 2 والمشروعات بالرياض.",
        "tags": ["السعودية", "مقاولات"],
        "activity": ("call", "تأكيد موعد اجتماع الديمو بالرياض"),
    },
    {
        "full_name": "أ. سارة المنصور",
        "email": "sara@dar-alomran.eg",
        "phone": "+201112223344",
        "company": "دار العمران للتطوير العقاري",
        "stage": "lead",
        "notes": "إدارة أقساط وشيكات 900 وحدة سكنية.",
        "tags": ["تطوير عقاري"],
        "activity": ("email", "إرسال دراسة حالة التطوير العقاري"),
    },
    {
        "full_name": "أ. كريم عبد العزيز",
        "email": "karim@nilefleet-rent.eg",
        "phone": "+201223334455",
        "company": "النيل السريع لتأجير السيارات",
        "stage": "lead",
        "notes": "إدارة أسطول 450 سيارة وصيانة دورية.",
        "tags": ["أساطيل"],
        "activity": ("call", "مكالمة استكشاف احتياجات الصيانة"),
    },
)


async def _seed_demo_contacts(
    sf: async_sessionmaker[AsyncSession],
    seq_svc: SequenceService,
    *,
    org_id: UUID,
    owner_id: UUID,
) -> int:
    """Idempotently seed realistic Arabic contacts, tags, and activities for `/app/contacts`."""
    tag_colors = {
        "VIP": "emerald",
        "مقاولات": "odoo",
        "Enterprise": "indigo",
        "السعودية": "blue",
        "تطوير عقاري": "orange",
        "أساطيل": "rose",
    }
    created = 0
    async with tenant_transaction(org_id, sf) as session:
        existing_tags = {t.name: t.id for t in (await session.execute(select(ContactTag))).scalars().all()}
        for name, color in tag_colors.items():
            if name not in existing_tags:
                t = ContactTag(org_id=org_id, name=name, color=color)
                session.add(t)
                await session.flush()
                existing_tags[name] = t.id
        existing_emails = {
            c.lower() for c in (await session.execute(select(Contact.email))).scalars().all() if c
        }

    for item in DEMO_CONTACTS:
        if item["email"].lower() in existing_emails:
            continue
        code = await seq_svc.next_code(org_id, "contacts.contact", default_prefix="CNT/")
        async with tenant_transaction(org_id, sf) as session:
            rec = Contact(
                org_id=org_id,
                code=code,
                full_name=item["full_name"],
                email=item["email"],
                phone=item["phone"],
                company=item["company"],
                stage=item["stage"],
                notes=item["notes"],
                owner_id=owner_id,
            )
            session.add(rec)
            await session.flush()
            for tname in item["tags"]:
                tid = existing_tags.get(tname)
                if tid is not None:
                    session.add(ContactTagRel(org_id=org_id, contact_id=rec.id, tag_id=tid))
            act_type, act_summary = item["activity"]
            session.add(
                ContactActivity(
                    org_id=org_id,
                    contact_id=rec.id,
                    activity_type=act_type,
                    summary=act_summary,
                )
            )
            created += 1
    return created


async def _seed_platform_v17_features(
    *,
    sf: async_sessionmaker[AsyncSession],
    auth: AuthService,
    rag: HybridRAGService,
    runtime: DurableAgentRuntime,
    scheduler_bridge: AISalesCampaignSchedulerBridge,
    settings_svc: AISalesSettingsService,
    actor: OrgContext,
) -> dict[str, int]:
    """Seed v1.7 platform features: safe dry-run settings, worker jobs, RAG docs, HITL run, API key."""
    # 1. Ensure safe demo AI Sales settings (email_dry_run=True)
    current_cfg = await settings_svc.get_settings(actor.org_id, auth)
    profile = current_cfg.get("company_profile") or {}
    if not profile.get("company_name"):
        await settings_svc.save_settings(
            actor=actor,
            auth_service=auth,
            email_dry_run=True,
            daily_email_cap=25,
            sending_start_hour=8,
            sending_end_hour=20,
            company_profile={
                "company_name": "شركة النيل الذكية للحلول السحابية — Odoo 19 Partner",
                "value_proposition": (
                    "نُمكن شركات المقاولات والتطوير العقاري في مصر والسعودية من أتمتة المستخلصات "
                    "ومراكز التكلفة والفاتورة الإلكترونية على Odoo 19."
                ),
            },
        )

    # 2. Provision default AI Sales background worker jobs (IMAP Poller + Sequence Drip)
    jobs_created = await scheduler_bridge.provision_default_workers(actor.org_id)

    # 3. Seed 3 ACL-protected Company Knowledge Base RAG documents (idempotent by source_uri)
    async with tenant_transaction(actor.org_id, sf) as session:
        existing_uris = set((await session.execute(select(RagDocument.source_uri))).scalars().all())
    rag_created = 0
    for doc in DEMO_RAG_DOCS:
        if doc["source_uri"] in existing_uris:
            continue
        await rag.ingest_document(
            org_id=actor.org_id,
            title=doc["title"],
            content=doc["content"],
            allowed_roles=doc["allowed_roles"],
            source_uri=doc["source_uri"],
            metadata={"seed": "demo_v17"},
        )
        rag_created += 1

    # 4. Seed 1 pending LangGraph HITL approval run so `/app/approvals` is immediately actionable
    async with tenant_transaction(actor.org_id, sf) as session:
        pending_runs = (
            await session.execute(select(AgentRun.id).where(AgentRun.status == "awaiting_approval"))
        ).scalars().all()
    hitl_created = 0
    if not pending_runs:
        await runtime.start_run(
            org_id=actor.org_id,
            user_id=actor.user_id,
            graph_name="ai_sales_pricing_approval",
            payload={
                "action_name": "approve_enterprise_discount_quote",
                "lead_company": "الأهرام للتشييد والبنية التحتية",
                "estimated_employees": 340,
                "requested_discount_pct": 12,
                "summary": "طلب موافقة مدير المبيعات على عرض سعر مؤسسي لعدد 4 فروع + ربط ETA",
            },
        )
        hitl_created = 1

    # 5. Seed 1 active Demo API Key so `/app/api-keys` demonstrates key listing & revocation
    existing_keys = await auth.list_api_keys(actor.org_id)
    key_created = 0
    if not existing_keys:
        await auth.create_api_key(
            actor=actor,
            name="Demo Integration & MCP Key",
            scopes=["ai_sales:read", "ai_sales:write", "rag:read"],
            expires_days=90,
        )
        key_created = 1

    return {
        "worker_jobs_created": len(jobs_created),
        "rag_docs_created": rag_created,
        "hitl_runs_created": hitl_created,
        "api_keys_created": key_created,
    }


async def seed(cfg: Settings | None = None, *, org_slug: str = "demo") -> dict[str, Any]:
    """Run full idempotent local demo seeding honoring `aifw.conf` and environment variables."""
    active_cfg = cfg or get_settings()
    engine = make_async_engine(cfg=active_cfg)
    try:
        sf = make_session_factory(engine)
        bus = EventBus()
        chatter = ChatterService(sf)
        seq_svc = SequenceService(sf)
        runtime = DurableAgentRuntime(sf, cfg=active_cfg)
        auth = AuthService(sf, cfg=active_cfg)
        rag = HybridRAGService(sf, cfg=active_cfg)
        settings_svc = AISalesSettingsService(sf)
        automation = AutomationEngine(sf, chatter=chatter, agent_runtime=runtime, event_bus=bus)
        scheduler = SchedulerService(sf, automation_engine=automation)
        scheduler_bridge = AISalesCampaignSchedulerBridge(sf, scheduler=scheduler)

        org_id, admin_id = await _ensure_demo_orgs_and_users(sf, auth, org_slug=org_slug)
        actor = OrgContext(
            org_id=org_id,
            user_id=admin_id,
            role="tenant_admin",
            is_superadmin=True,
            permissions=frozenset({"*:*"}),
        )
        base = AISalesService(
            sf,
            event_bus=bus,
            chatter=chatter,
            sequences=seq_svc,
            agent_runtime=runtime,
            auth_service=auth,
            rag_service=rag,
        )
        studio = AISalesStudioService(
            sf,
            event_bus=bus,
            chatter=chatter,
            sequences=seq_svc,
            agent_runtime=runtime,
        )

        # 1. Seed 3 Arabic vertical campaigns if missing
        existing_camps = await studio.list_campaigns_enriched(org_id)
        camp_by_sector: dict[str, UUID] = {c["sector"]: UUID(c["id"]) for c in existing_camps}
        for sector, tmpl_id in (
            ("construction", "construction_eg_odoo"),
            ("real_estate", "real_estate_eg_sa"),
            ("car_rental", "car_rental_sandbox"),
        ):
            if sector not in camp_by_sector:
                created = await studio.create_campaign_from_template(actor=actor, template_id=tmpl_id)
                camp_by_sector[sector] = UUID(created["id"])

        # 2. Seed all 8 realistic leads across every pipeline stage
        await _seed_leads_and_actions(
            sf=sf, base=base, actor=actor, camp_by_sector=camp_by_sector, admin_id=admin_id
        )

        # 3. Seed Lookalike campaign if none yet
        async with tenant_transaction(org_id, sf) as session:
            has_lookalike = (
                await session.execute(select(SalesCampaign).where(SalesCampaign.is_lookalike.is_(True)).limit(1))
            ).scalar_one_or_none()
        if has_lookalike is None:
            await studio.create_lookalike_campaign(actor=actor)

        # 4. Seed 2 Forensic 8-Stage Workflow Runs if none yet
        await _seed_workflow_runs(sf, studio, org_id=org_id, camp_by_sector=camp_by_sector)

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

        # 6. Seed v1.7 features (safe dry-run settings, worker jobs, RAG docs, HITL approval, API key)
        extras = await _seed_platform_v17_features(
            sf=sf,
            auth=auth,
            rag=rag,
            runtime=runtime,
            scheduler_bridge=scheduler_bridge,
            settings_svc=settings_svc,
            actor=actor,
        )

        # 7. Seed rich contacts for `/app/contacts`
        contacts_created = await _seed_demo_contacts(sf, seq_svc, org_id=org_id, owner_id=admin_id)
        extras["contacts_created"] = contacts_created

        # 8. Seed initial in-app notifications (idempotent)
        notif_svc = NotificationService(sf)
        existing_notifs = await notif_svc.list_for_user(org_id=org_id, user_id=admin_id, limit=5)
        notifs_created = 0
        if not existing_notifs:
            for kind, title, body, link_url, src in (
                (
                    "success",
                    "عميل مهتم جاهز للتسليم",
                    "شركة المقاولون العرب للتشييد أبدت اهتماماً بباقة Odoo 19 للمستخلصات.",
                    "/app/ai-sales-inbox",
                    "ai_sales.lead_interested",
                ),
                (
                    "warning",
                    "موافقة بشرية (HITL) بانتظارك",
                    "يوجد طلب اعتماد لإرسال مسودة تواصل مخصصة في مركز موافقات الوكلاء.",
                    "/app/approvals",
                    "ai_sales.hitl_pending",
                ),
                (
                    "info",
                    "بيئة التجربة جاهزة (v1.8.0)",
                    "تم تجهيز بيانات المبيعات الذكية، جهات الاتصال، المعرفة (RAG)، ونظام الإشعارات.",
                    "/app/ai-sales-studio",
                    "platform.demo_ready",
                ),
            ):
                await notif_svc.notify(
                    org_id=org_id,
                    title=title,
                    body=body,
                    kind=kind,
                    link_url=link_url,
                    source_event=src,
                )
                notifs_created += 1
        extras["notifications_created"] = notifs_created

        summary = await studio.get_studio_summary(org_id)
        result = {"database": active_cfg.active_db_name, "org_slug": org_slug, "studio": summary, "v17_seeded": extras}
        print("=" * 72)
        print(f"Demo Data Ready on PostgreSQL DB: {active_cfg.active_db_name}")
        print(f"Primary Demo Organization       : {org_slug} (branch-riyadh = empty isolated branch)")
        print("Demo Accounts (password)        : admin@demo.local (Admin#2026) | manager@demo.local (Manager#2026)")
        print("                                : member@demo.local (Member#2026) | viewer@demo.local (Viewer#2026)")
        print(
            f"Seeded Totals in '{org_slug}'        : leads={summary['total_leads']} | campaigns={summary['campaigns_count']} "
            f"| sequences={summary['sequences_count']} | runs={summary['runs_count']} | new_contacts={contacts_created}"
        )
        print(f"Open in browser                 : http://{active_cfg.app_host}:{active_cfg.app_port}/auth/login")
        print("=" * 72)
        return result
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(seed())
