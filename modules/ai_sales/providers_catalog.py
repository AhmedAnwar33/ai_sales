"""Static catalogs, presets, geographic bounding boxes, and campaign templates for AI Sales."""

from __future__ import annotations

from typing import Any

OVERPASS_ENDPOINTS: tuple[str, ...] = (
    "https://overpass-api.de/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
)

COUNTRY_BBOXES: dict[str, tuple[float, float, float, float]] = {
    "EG": (29.7, 30.8, 31.3, 32.0),
    "SA": (24.4, 46.3, 25.1, 47.1),
    "AE": (24.9, 55.0, 25.4, 55.6),
}

CITY_BBOXES: dict[str, tuple[float, float, float, float]] = {
    "cairo": (29.90, 31.10, 30.22, 31.55),
    "new cairo": (29.95, 31.35, 30.15, 31.72),
    "giza": (29.85, 30.80, 30.12, 31.25),
    "6th of october": (29.85, 30.82, 30.06, 31.08),
    "alexandria": (31.05, 29.75, 31.35, 30.12),
    "mansoura": (30.98, 31.30, 31.12, 31.48),
    "tanta": (30.72, 30.93, 30.86, 31.08),
    "riyadh": (24.45, 46.40, 25.05, 47.05),
    "jeddah": (21.30, 39.05, 21.80, 39.35),
    "dammam": (26.20, 49.90, 26.55, 50.25),
    "khobar": (26.15, 50.08, 26.40, 50.28),
    "dubai": (24.95, 55.10, 25.35, 55.50),
}

SECTOR_FILTERS: dict[str, str] = {
    "construction": "construct|contract|build|engineer|مقاولات|إنشاء|هندسة|تشييد",
    "real_estate": "real estate|develop|property|عقار|تطوير|استثمار عقاري",
    "car_rental": "car rental|rent a car|fleet|تأجير سيارات|ايجار سيارات|ليموزين",
    "manufacturing": "factory|manufactur|industrial|مصنع|تصنيع|صناعات",
    "logistics": "logistics|freight|shipping|شحن|لوجستيات|نقل",
    "healthcare": "hospital|clinic|medical|مستشفى|عيادات|طبي",
}

NOISE_DOMAINS_OR_NAMES: tuple[str, ...] = (
    "aqarmap",
    "freecomp",
    "olx.",
    "wuzzuf",
    "bayt.com",
    "software",
    "برمجيات",
    "شريك أودو",
    "مقهى",
    "مطعم",
)

ERP_SIGNATURES: dict[str, tuple[str, str]] = {
    "odoo": ("Odoo", r"(?:/web/login|/web/database/selector|odoo\.define|web\.assets_frontend)"),
    "sap": ("SAP", r"(?:sap-ui-core|sap/bc/ui5|s4hana)"),
    "dynamics": ("Microsoft Dynamics", r"(?:dynamics\.com|crm\.dynamics|axapta)"),
    "oracle": ("Oracle NetSuite", r"(?:netsuite\.com|oraclecloud)"),
    "zoho": ("Zoho", r"(?:zohocdn|zoho\.com/crm)"),
}

DEFAULT_SENDING_DAYS: tuple[int, ...] = (6, 0, 1, 2, 3)  # Sun-Thu in MENA
FREE_DOMAINS = frozenset({"gmail.com", "yahoo.com", "hotmail.com", "outlook.com", "example.com"})

WORKFLOW_STAGES_META: tuple[dict[str, Any], ...] = (
    {"number": 1, "key": "icp_queries", "icon": "ti-target-arrow"},
    {"number": 2, "key": "discovery", "icon": "ti-world-search"},
    {"number": 3, "key": "profiling", "icon": "ti-browser-check"},
    {"number": 4, "key": "enrich_verify", "icon": "ti-user-check"},
    {"number": 5, "key": "ai_scoring", "icon": "ti-brain"},
    {"number": 6, "key": "hitl_gate", "icon": "ti-shield-check"},
    {"number": 7, "key": "outreach_prep", "icon": "ti-mail-spark"},
    {"number": 8, "key": "crm_handover", "icon": "ti-building-skyscraper"},
)

CAMPAIGN_TEMPLATES: tuple[dict[str, Any], ...] = (
    {
        "template_id": "construction_eg_odoo",
        "sector": "construction",
        "country": "EG",
        "cities": ["Cairo", "Giza", "New Cairo", "Alexandria"],
        "keywords": ["محاسب مقاولات", "مستخلصات", "حصر كميات", "برنامج ERP"],
        "excluded_signals": ["شركة برمجيات", "شريك أودو", "دليل شركات", "aqarmap"],
        "target_roles": ["CEO", "CFO", "Operations Manager", "Cost Controller", "IT Manager"],
        "intent_phrases": ["محتاجين برنامج حسابات مقاولات", "نبحث عن ERP", "ترشيح سيستم مستخلصات"],
        "required_signals": ["NO_ERP_DETECTED", "HIRING_ROLE", "EXPANSION_PROJECT", "SOCIAL_BUYING_INTENT"],
        "signal_logic": "OR",
        "discovery_sources": ["osm_overpass", "mena_portals", "brave", "serper"],
        "autonomy_mode": "copilot",
        "schedule_interval": "manual",
    },
    {
        "template_id": "real_estate_eg_sa",
        "sector": "real_estate",
        "country": "SA",
        "cities": ["Riyadh", "Jeddah", "Cairo", "New Cairo"],
        "keywords": ["تطوير عقاري", "إدارة أقساط", "شيكات عملاء", "ERP عقاري"],
        "excluded_signals": ["سمسار", "دليل عقارات", "aqarmap"],
        "target_roles": ["CEO", "CFO", "Sales Director", "Operations Manager"],
        "intent_phrases": ["برنامج إدارة أقساط عقارية", "نظام مبيعات مطور عقاري"],
        "required_signals": ["NO_ERP_DETECTED", "EXPANSION_PROJECT", "TENDER_OR_NEWS_SIGNAL"],
        "signal_logic": "OR",
        "discovery_sources": ["osm_overpass", "mena_portals", "brave", "serper"],
        "autonomy_mode": "hybrid",
        "schedule_interval": "weekly",
    },
    {
        "template_id": "car_rental_sandbox",
        "sector": "car_rental",
        "country": "EG",
        "cities": ["Cairo", "Riyadh", "Jeddah"],
        "keywords": ["تأجير سيارات", "إدارة أسطول", "صيانة مركبات", "برنامج تأجير"],
        "excluded_signals": ["شركة برمجيات", "معرض مستعمل"],
        "target_roles": ["CEO", "Operations Manager", "Fleet Manager"],
        "intent_phrases": ["برنامج تأجير سيارات", "نظام إدارة أسطول وصيانة"],
        "required_signals": ["NO_ERP_DETECTED", "LEGACY_ERP_OR_EXCEL", "EXPANSION_PROJECT"],
        "signal_logic": "OR",
        "discovery_sources": ["osm_overpass", "mena_portals"],
        "autonomy_mode": "sandbox",
        "schedule_interval": "manual",
    },
)

DEFAULT_SEQUENCE_STEPS: tuple[dict[str, Any], ...] = (
    {
        "step_number": 1,
        "delay_days": 0,
        "angle": "initial_value_observation",
        "title_key": "ai_sales.seq_step_1",
        "subject_tpl": "فكرة عملية لإدارة مشاريع ومستخلصات {company_name}",
        "body_tpl": (
            "مرحباً فريق {company_name}، لاحظنا نشاطكم المميز في السوق، ونقدّم حلول Odoo 19 Enterprise "
            "لربط المستخلصات ومراكز التكلفة والفوترة الإلكترونية. هل يناسبكم اجتماع تعريفي مدته 15 دقيقة؟"
        ),
    },
    {
        "step_number": 2,
        "delay_days": 3,
        "angle": "case_study_followup",
        "title_key": "ai_sales.seq_step_2",
        "subject_tpl": "متابعة سريعة — تجربة مماثلة لشركات {sector}",
        "body_tpl": (
            "أهلاً مجدداً فريق {company_name}، خفّض عملاؤنا في نفس القطاع زمن مراجعة المستخلصات بنسبة 40% "
            "عبر Odoo 19. يسعدني إرسال ملخص عملي أو تحديد 10 دقائق للعرض."
        ),
    },
    {
        "step_number": 3,
        "delay_days": 7,
        "angle": "polite_breakup",
        "title_key": "ai_sales.seq_step_3",
        "subject_tpl": "هل الوقت غير مناسب حالياً لـ {company_name}؟",
        "body_tpl": (
            "مرحباً فريق {company_name}، أحترم وقتكم تماماً ولن أزعجكم برسائل إضافية. "
            "إذا كان تطوير نظام الـ ERP ضمن خطتكم للربع القادم أخبروني فقط لنرتب عرضاً في الوقت المناسب."
        ),
    },
)

__all__ = [
    "CAMPAIGN_TEMPLATES",
    "CITY_BBOXES",
    "COUNTRY_BBOXES",
    "DEFAULT_SENDING_DAYS",
    "DEFAULT_SEQUENCE_STEPS",
    "ERP_SIGNATURES",
    "FREE_DOMAINS",
    "NOISE_DOMAINS_OR_NAMES",
    "OVERPASS_ENDPOINTS",
    "SECTOR_FILTERS",
    "WORKFLOW_STAGES_META",
]
