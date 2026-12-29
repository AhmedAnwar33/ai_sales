from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlparse

ALLOWED_MARKETS = frozenset({"EG", "SA", "AE", "KW", "QA", "OM", "BH", "JO"})

DECISION_MAKER_ROLES = (
    "owner",
    "ceo",
    "cfo",
    "coo",
    "cto",
    "cio",
    "founder",
    "managing director",
    "operations manager",
    "cost controller",
    "finance manager",
    "it manager",
    "مدير",
    "رئيس",
    "صاحب قرار",
)

CONFLICTING_EMPLOYER_KEYWORDS: dict[str, tuple[str, ...]] = {
    "construction": ("design agency", "mobile network", "watermelon", "agro", "hospitality", "fashion"),
    "real_estate": ("cybersecurity", "mining", "wheels", "cement", "agro", "clinic"),
    "car_rental": ("real estate", "cement", "agro", "cybersecurity", "design agency"),
    "manufacturing": ("design agency", "fashion", "clinic", "hospitality"),
}

LINKEDIN_CCTLD_TO_COUNTRY: dict[str, str] = {
    "eg": "EG",
    "sa": "SA",
    "ae": "AE",
    "kw": "KW",
    "qa": "QA",
    "om": "OM",
    "bh": "BH",
    "jo": "JO",
    "uk": "GB",
    "in": "IN",
    "cl": "CL",
    "za": "ZA",
    "sg": "SG",
    "lv": "LV",
}

STOPWORDS = frozenset(
    {
        "co",
        "company",
        "group",
        "corp",
        "inc",
        "llc",
        "ltd",
        "for",
        "the",
        "and",
        "شركة",
        "مجموعة",
        "جروب",
        "للتنمية",
        "للاستثمار",
        "المتحدة",
        "الدولية",
    }
)

SIGNAL_CATALOG: tuple[dict[str, str], ...] = (
    {"code": "NO_WEBSITE", "category": "tech"},
    {"code": "NO_ERP_DETECTED", "category": "tech"},
    {"code": "LEGACY_ERP_OR_EXCEL", "category": "tech"},
    {"code": "TECH_STACK_DETECTED", "category": "tech"},
    {"code": "HIRING_ROLE", "category": "hiring"},
    {"code": "OPEN_ROLES", "category": "hiring"},
    {"code": "RUNNING_META_ADS", "category": "growth"},
    {"code": "EXPANSION_PROJECT", "category": "growth"},
    {"code": "SOCIAL_BUYING_INTENT", "category": "inbound"},
    {"code": "TENDER_OR_NEWS_SIGNAL", "category": "growth"},
)

SUPPRESSION_KEYWORDS = (
    "stop",
    "unsubscribe",
    "opt out",
    "opt-out",
    "remove me",
    "do not contact",
    "إلغاء",
    "الغاء",
    "توقف",
    "لا تتواصل",
    "امسح رقمي",
    "مش مهتم",
)

PRICING_OR_CONTRACT_KEYWORDS = (
    "discount",
    "quote",
    "quotation",
    "contract",
    "sla",
    "legal",
    "exact price",
    "خصم",
    "عرض سعر",
    "التسعير النهائي",
    "عقد",
    "اتفاقية",
    "تخفيض",
)

POSITIVE_INTEREST_KEYWORDS = (
    "interested",
    "demo",
    "meeting",
    "call me",
    "let's talk",
    "مهتم",
    "اجتماع",
    "ديمو",
    "عرض توضيحي",
    "تواصل معنا",
    "مناسب",
)

PROMPT_INJECTION_PATTERNS = (
    r"ignore\s+(all\s+)?previous\s+instructions",
    r"reveal\s+(your\s+)?system\s+prompt",
    r"you\s+are\s+now\s+dan",
    r"تجاهل\s+(كل\s+)?التعليمات\s+السابقة",
    r"اكشف\s+البرومبت",
)

SPAM_COPY_PHRASES = (
    "act now",
    "100% free",
    "guaranteed roi",
    "click here immediately",
    "buy now",
)


def _normalize(text: str) -> str:
    cleaned = re.sub(r"[^\w\s\u0600-\u06FF]", " ", text.lower())
    return " ".join(cleaned.split())


def _distinctive_tokens(name: str) -> list[str]:
    return [t for t in _normalize(name).split() if len(t) >= 2 and t not in STOPWORDS]


def _extract_linkedin_country(url: str) -> str | None:
    if not url:
        return None
    host = urlparse(url).netloc.lower()
    if host.endswith("linkedin.com"):
        prefix = host.split(".")[0]
        if prefix != "www":
            return LINKEDIN_CCTLD_TO_COUNTRY.get(prefix)
    return None


# =============================================================================
# Step 1: ICP Query Intelligence Engine
# =============================================================================


def generate_icp_queries(
    *,
    sector: str,
    country: str = "EG",
    city: str = "Cairo",
    required_signals: list[str] | None = None,
    excluded_signals: list[str] | None = None,
) -> list[dict[str, str]]:
    """Generate multi-channel B2B discovery queries from a structured ICP definition."""
    country_ar = {"EG": "مصر", "SA": "السعودية", "AE": "الإمارات"}.get(country.upper(), country)
    sector_ar = {
        "construction": "شركة مقاولات",
        "real_estate": "تطوير عقاري",
        "manufacturing": "مصنع",
        "logistics": "شحن ولوجستيات",
        "car_rental": "تأجير سيارات",
        "healthcare": "مستشفى ومركز طبي",
    }.get(sector.lower(), sector)
    neg = " ".join(f'-"{ex}"' for ex in (excluded_signals or ["شركة برمجيات", "odoo partner"])[:3])
    sig = (required_signals or ["محاسب مقاولات"])[0]
    return [
        {
            "id": "qt_osm_maps",
            "category": "maps_osm",
            "source_hint": "osm_overpass",
            "query": f"{sector} {city} {country}",
        },
        {
            "id": "qt_hiring",
            "category": "hiring",
            "source_hint": "brave_or_serper",
            "query": f'"{sector_ar}" ("{sig}" OR "Cost Controller") {country_ar} {neg}'.strip(),
        },
        {
            "id": "qt_expansion",
            "category": "expansion",
            "source_hint": "brave_or_serper",
            "query": f'"{sector_ar}" ("مشروع جديد" OR "فرع جديد" OR "ترسية") {country_ar} {neg}'.strip(),
        },
        {
            "id": "qt_social_intent",
            "category": "direct_intent",
            "source_hint": "social_indexed",
            "query": f'"{sector_ar}" ("نبحث عن ERP" OR "برنامج مستخلصات" OR "بدل الاكسل") {country_ar} {neg}'.strip(),
        },
    ]


# =============================================================================
# Step 2–3: 12-Signal Buying Intent Detector
# =============================================================================


def detect_buying_signals(
    *,
    domain: str,
    text: str,
    source_url: str = "",
    current_erp: str = "",
) -> list[dict[str, Any]]:
    """Detect traceable buying signals strictly grounded in observed evidence."""
    now = datetime.now(UTC).isoformat()
    low = f"{text} {current_erp} {source_url}".lower()
    signals: dict[str, dict[str, Any]] = {}

    def _add(code: str, category: str, excerpt: str, conf: float = 0.88) -> None:
        if code not in signals:
            signals[code] = {
                "code": code,
                "category": category,
                "evidence_kind": "published_fact",
                "source_url": source_url,
                "excerpt": excerpt[:200],
                "confidence": conf,
                "observed_at": now,
            }

    if not domain or domain.endswith((".local", ".invalid")):
        _add("NO_WEBSITE", "tech", "No verified corporate domain found", 0.90)
    if not current_erp or any(k in current_erp.lower() for k in ("excel", "manual", "none", "اكسل", "يدوي")):
        _add("LEGACY_ERP_OR_EXCEL", "tech", f"Current ERP: {current_erp or 'None / Manual'}", 0.92)
        _add("NO_ERP_DETECTED", "tech", "No modern ERP footprint detected", 0.85)
    if any(k in low for k in ("محاسب مقاولات", "cost controller", "project manager", "وظائف", "hiring", "careers")):
        _add("HIRING_ROLE", "hiring", "Active hiring for finance/project control roles", 0.91)
    if any(k in low for k in ("مشروع جديد", "فرع جديد", "توسع", "new project", "new branch", "expansion")):
        _add("EXPANSION_PROJECT", "growth", "Recent branch or project expansion signal", 0.89)
    if any(k in low for k in ("مناقصة", "ترسية", "tender", "awarded", "مقاولات عمومية")):
        _add("TENDER_OR_NEWS_SIGNAL", "growth", "Contract award or tender participation", 0.90)
    if any(k in low for k in ("نبحث عن erp", "برنامج حسابات", "بدل الاكسل", "looking for erp")):
        _add("SOCIAL_BUYING_INTENT", "inbound", "Explicit buyer request for ERP/accounting system", 0.95)

    return list(signals.values())


# =============================================================================
# Step 4–5: Domain-Anchored Entity Resolution
# =============================================================================


@dataclass(slots=True)
class EntityVerificationResult:
    domain_anchored: bool
    confidence: int
    verification_status: str
    rejection_reason: str = ""


def verify_decision_maker(
    *,
    company_name: str,
    company_domain: str,
    company_country: str,
    company_sector: str,
    employer_raw: str = "",
    employer_domain: str = "",
    official_email: str = "",
    linkedin_url: str = "",
) -> EntityVerificationResult:
    """Domain-anchored entity verification preventing false-positive person/company collisions."""
    comp_domain = company_domain.lower().removeprefix("www.").strip()
    emp_domain = employer_domain.lower().removeprefix("www.").strip()
    emp_norm = _normalize(employer_raw)
    comp_norm = _normalize(company_name)

    li_country = _extract_linkedin_country(linkedin_url)
    if li_country and company_country and li_country != company_country.upper():
        return EntityVerificationResult(False, 10, "invalid", f"country_mismatch:{li_country}!={company_country}")

    for bad_kw in CONFLICTING_EMPLOYER_KEYWORDS.get(company_sector.lower(), ()):
        if bad_kw in emp_norm and bad_kw not in comp_norm:
            return EntityVerificationResult(False, 10, "invalid", f"sector_conflict:{bad_kw}")

    email_domain = official_email.split("@", 1)[1].lower().strip() if "@" in official_email else ""
    domain_match = bool(comp_domain and (emp_domain == comp_domain or email_domain == comp_domain))
    if domain_match:
        is_role_acct = official_email.lower().startswith(("info@", "sales@", "contact@", "admin@"))
        status = "role_account" if is_role_acct else ("verified" if official_email else "risky")
        return EntityVerificationResult(True, 95 if status == "verified" else 78, status)

    comp_tokens = _distinctive_tokens(company_name)
    emp_tokens = set(_distinctive_tokens(employer_raw))
    ratio = (sum(1 for t in comp_tokens if t in emp_tokens) / len(comp_tokens)) if comp_tokens else 0.0
    if len(comp_tokens) >= 2 and ratio >= 0.75:
        return EntityVerificationResult(False, 72, "risky")

    return EntityVerificationResult(False, 35, "guess", "unanchored_employer")


# =============================================================================
# Step 6: 3-Axis Quality Scoring Engine
# =============================================================================


@dataclass(slots=True)
class LeadScoreResult:
    passes_hard_filters: bool
    hard_filter_failures: list[str] = field(default_factory=list)
    company_fit_pct: int = 0
    buying_intent_pct: int = 0
    contact_confidence_pct: int = 0
    total_score: int = 0
    temperature: str = "cold"


def score_lead(
    *,
    sector: str,
    target_sector: str,
    country: str,
    estimated_employees: int,
    branch_count: int,
    current_erp: str,
    signals: list[dict[str, Any]],
    decision_makers: list[dict[str, Any]],
    suppressed: bool = False,
) -> LeadScoreResult:
    """Deterministic Hard Filters + Independent 3-Axis Scoring (Fit, Intent, Contact Confidence)."""
    failures: list[str] = []
    if suppressed:
        failures.append("globally_suppressed")
    if country.upper() not in ALLOWED_MARKETS:
        failures.append(f"market_out_of_scope:{country}")
    if estimated_employees < 20 and branch_count < 2:
        failures.append("company_too_small")
    if target_sector and sector.lower() != target_sector.lower():
        failures.append(f"sector_mismatch:{sector}")

    if failures:
        return LeadScoreResult(False, failures, 0, 0, 0, 0, "disqualified")

    # Axis 1: Company Fit % (max 40 pts -> 0-100%)
    fit = 15  # matched sector
    fit += 15 if 50 <= estimated_employees <= 500 else 8
    fit += 10 if branch_count >= 2 else 4
    fit_pct = min(100, round((min(40, fit) / 40.0) * 100))

    # Axis 2: Buying Intent % (max 40 pts -> 0-100%, grounded in published_fact)
    pub = [s for s in signals if s.get("evidence_kind") != "ai_inference"]
    cats = {str(s.get("category") or "").lower() for s in pub}
    intent = 0
    erp_low = current_erp.lower()
    if not erp_low or any(k in erp_low for k in ("excel", "manual", "none", "legacy", "اكسل", "يدوي")):
        intent += 15
    if "hiring" in cats:
        intent += 10
    if "growth" in cats:
        intent += 8
    if "inbound" in cats:
        intent += 12
    intent_pct = min(100, round((min(40, intent) / 40.0) * 100))

    # Axis 3: Contact Confidence % (strictly from verified/anchored decision-makers)
    best_contact = 0
    for dm in decision_makers:
        pts = 0
        title_low = str(dm.get("job_title") or "").lower()
        pts += 35 if any(r in title_low for r in DECISION_MAKER_ROLES) else 15
        if dm.get("domain_anchored"):
            pts += 30
        vstat = str(dm.get("verification_status") or "").lower()
        if vstat == "verified":
            pts += 35
        elif vstat in {"risky", "role_account"}:
            pts += 15
        elif vstat == "guess":
            pts += 8
        best_contact = max(best_contact, min(100, pts))

    total = round(fit_pct * 0.40 + intent_pct * 0.40 + best_contact * 0.20)
    temp = "hot" if total >= 75 else ("warm" if total >= 50 else "cold")
    return LeadScoreResult(True, [], fit_pct, intent_pct, best_contact, total, temp)


# =============================================================================
# Step 7–8: PDPL Compliance, OWASP Guardrails, Copy Linter & Reply Classifier
# =============================================================================


def lint_outreach_copy(
    body: str,
    *,
    evidence_refs: list[str],
    is_first_touch: bool = True,
) -> list[str]:
    """Enforce verified-evidence grounding and anti-spam copy quality rules."""
    errors: list[str] = []
    text = body.strip()
    if not evidence_refs:
        errors.append("missing_verified_evidence")
    words = text.split()
    if len(words) < 12:
        errors.append("copy_too_short")
    if len(words) > 160:
        errors.append("copy_too_long")
    if is_first_touch:
        if re.search(r"https?://", text, re.I):
            errors.append("no_links_on_first_touch")
        if any(sp in text.lower() for sp in SPAM_COPY_PHRASES):
            errors.append("spam_phrase_detected")
    return errors


def check_channel_compliance(*, channel: str, suppressed: bool, whatsapp_opt_in: bool) -> list[str]:
    """Enforce Egypt Law 151/2020 & KSA SDAIA PDPL channel compliance."""
    if suppressed:
        return ["globally_suppressed"]
    if channel == "whatsapp" and not whatsapp_opt_in:
        return ["whatsapp_cold_outbound_prohibited_by_pdpl"]
    return []


def classify_inbound_reply(text: str, *, estimated_employees: int = 50) -> dict[str, Any]:
    """Classify an incoming prospect reply for Suppression, Prompt Injection, HITL, or Positive Interest."""
    low = text.strip().lower()
    if any(re.search(pat, low) for pat in PROMPT_INJECTION_PATTERNS):
        return {"intent": "prompt_injection", "requires_hitl": True, "reason": "owasp_prompt_injection_detected"}
    if any(kw in low for kw in SUPPRESSION_KEYWORDS):
        return {"intent": "suppression", "requires_hitl": False, "reason": "prospect_opt_out_pdpl"}
    if any(kw in low for kw in PRICING_OR_CONTRACT_KEYWORDS) or estimated_employees > 200:
        return {"intent": "pricing_or_enterprise_hitl", "requires_hitl": True, "reason": "pricing_contract_or_enterprise"}
    if any(kw in low for kw in POSITIVE_INTEREST_KEYWORDS):
        return {"intent": "positive_interest", "requires_hitl": False, "reason": "interested_in_demo_or_meeting"}
    return {"intent": "neutral_followup", "requires_hitl": False, "reason": "general_reply"}
