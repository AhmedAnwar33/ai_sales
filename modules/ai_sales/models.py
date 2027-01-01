from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy.orm import Mapped

from framework.runtime import fields
from framework.runtime.db import CoreBase, TenantMixin


class SalesCampaign(CoreBase, TenantMixin):
    """ICP & 8-Stage Workflow Targeting Campaign."""

    __tablename__ = "mod_ai_sales_campaigns"

    id: Mapped[UUID] = fields.Id()
    code: Mapped[str] = fields.Char(64, index=True, default="")
    name: Mapped[str] = fields.Char(180, required=True, default=None)
    sector: Mapped[str] = fields.Selection(
        ("construction", "real_estate", "manufacturing", "logistics", "car_rental", "healthcare"),
        default="construction",
    )
    country: Mapped[str] = fields.Char(8, default="EG")
    city: Mapped[str] = fields.Char(80, default="Cairo")
    min_employees: Mapped[int] = fields.Integer(default=20)
    max_employees: Mapped[int] = fields.Integer(default=500)
    target_roles_json: Mapped[list[str]] = fields.Json(default_factory=list)
    pain_points_json: Mapped[list[str]] = fields.Json(default_factory=list)
    required_signals_json: Mapped[list[str]] = fields.Json(default_factory=list)
    excluded_signals_json: Mapped[list[str]] = fields.Json(default_factory=list)
    generated_queries_json: Mapped[list[dict[str, Any]]] = fields.Json(default_factory=list)
    autonomy_mode: Mapped[str] = fields.Selection(("copilot", "hybrid", "sandbox"), default="copilot")
    schedule_interval: Mapped[str] = fields.Selection(("manual", "daily", "weekly"), default="manual")
    signal_logic: Mapped[str] = fields.Selection(("OR", "AND"), default="OR")
    source_website_url: Mapped[str] = fields.Char(512, default="")
    discovery_sources_json: Mapped[list[str]] = fields.Json(default_factory=list)
    keywords_json: Mapped[list[str]] = fields.Json(default_factory=list)
    cities_json: Mapped[list[str]] = fields.Json(default_factory=list)
    intent_phrases_json: Mapped[list[str]] = fields.Json(default_factory=list)
    workflow_config_json: Mapped[dict[str, Any]] = fields.Json(default_factory=dict)
    is_lookalike: Mapped[bool] = fields.Boolean(default=False)
    is_active: Mapped[bool] = fields.Boolean(default=True)

    lead_ids = fields.One2many("SalesLead", back_populates="campaign")
    run_ids = fields.One2many("SalesWorkflowRun", back_populates="campaign")


class SalesLead(CoreBase, TenantMixin):
    """B2B Target Company & Opportunity moving through the 10-Step AI Sales Lifecycle."""

    __tablename__ = "mod_ai_sales_leads"

    id: Mapped[UUID] = fields.Id()
    code: Mapped[str] = fields.Char(64, index=True, default="")
    campaign_id: Mapped[UUID | None] = fields.Many2one("mod_ai_sales_campaigns", required=False, ondelete="SET NULL")
    company_name: Mapped[str] = fields.Char(180, required=True, default=None)
    domain: Mapped[str] = fields.Char(180, index=True, default="")
    sector: Mapped[str] = fields.Char(64, default="construction")
    country: Mapped[str] = fields.Char(8, default="EG")
    city: Mapped[str] = fields.Char(80, default="Cairo")
    estimated_employees: Mapped[int] = fields.Integer(default=50)
    branch_count: Mapped[int] = fields.Integer(default=1)
    current_erp: Mapped[str] = fields.Char(120, default="Excel / Manual")
    source_provider: Mapped[str] = fields.Char(64, default="manual")
    source_url: Mapped[str] = fields.Char(512, default="")
    stage: Mapped[str] = fields.Selection(
        ("discovered", "enriched", "scored", "outreach_sent", "replied", "interested", "handed_off", "disqualified"),
        default="discovered",
    )
    temperature: Mapped[str] = fields.Selection(("hot", "warm", "cold", "disqualified"), default="cold")
    company_fit_pct: Mapped[int] = fields.Integer(default=0)
    buying_intent_pct: Mapped[int] = fields.Integer(default=0)
    contact_confidence_pct: Mapped[int] = fields.Integer(default=0)
    total_score: Mapped[int] = fields.Integer(default=0)
    signals_json: Mapped[list[dict[str, Any]]] = fields.Json(default_factory=list)
    hard_filter_failures_json: Mapped[list[str]] = fields.Json(default_factory=list)
    suppressed: Mapped[bool] = fields.Boolean(default=False)
    suppression_reason: Mapped[str] = fields.Char(160, default="")
    handoff_summary: Mapped[str] = fields.Text(default="")
    odoo_lead_id: Mapped[str] = fields.Char(64, default="")
    expected_revenue: Mapped[int] = fields.Integer(default=15000)
    approval_status: Mapped[str] = fields.Selection(
        ("none", "pending", "approved", "deferred", "rejected"),
        default="none",
    )
    approval_note: Mapped[str] = fields.Text(default="")
    owner_id: Mapped[UUID | None] = fields.Many2one("users", required=False, ondelete="SET NULL")
    notes: Mapped[str] = fields.Text(default="")

    campaign = fields.Many2oneRel("SalesCampaign", back_populates="lead_ids")
    owner = fields.Many2oneRel("User", foreign_keys="[SalesLead.owner_id]")
    decision_maker_ids = fields.One2many("LeadDecisionMaker", back_populates="lead")
    outreach_ids = fields.One2many("OutreachMessage", back_populates="lead")


class LeadDecisionMaker(CoreBase, TenantMixin):
    """Decision-maker contact anchored & verified via EntityResolutionPolicy (Steps 4–5)."""

    __tablename__ = "mod_ai_sales_decision_makers"

    id: Mapped[UUID] = fields.Id()
    lead_id: Mapped[UUID] = fields.Many2one("mod_ai_sales_leads", required=True, ondelete="CASCADE")
    full_name: Mapped[str] = fields.Char(160, required=True, default=None)
    job_title: Mapped[str] = fields.Char(120, default="")
    official_email: Mapped[str] = fields.Char(255, default="")
    phone: Mapped[str] = fields.Char(64, default="")
    linkedin_url: Mapped[str] = fields.Char(512, default="")
    employer_raw: Mapped[str] = fields.Char(180, default="")
    employer_domain: Mapped[str] = fields.Char(180, default="")
    domain_anchored: Mapped[bool] = fields.Boolean(default=False)
    verification_status: Mapped[str] = fields.Selection(
        ("verified", "risky", "role_account", "guess", "invalid"),
        default="guess",
    )
    confidence: Mapped[int] = fields.Integer(default=0)
    rejection_reason: Mapped[str] = fields.Char(180, default="")
    whatsapp_opt_in: Mapped[bool] = fields.Boolean(default=False)

    lead = fields.Many2oneRel("SalesLead", back_populates="decision_maker_ids")


class OutreachMessage(CoreBase, TenantMixin):
    """PDPL-guarded outbound outreach & inbound reply history (Steps 7–8)."""

    __tablename__ = "mod_ai_sales_outreach"

    id: Mapped[UUID] = fields.Id()
    lead_id: Mapped[UUID] = fields.Many2one("mod_ai_sales_leads", required=True, ondelete="CASCADE")
    direction: Mapped[str] = fields.Selection(("outbound", "inbound"), default="outbound")
    channel: Mapped[str] = fields.Selection(("email", "whatsapp", "linkedin"), default="email")
    subject: Mapped[str] = fields.Char(220, default="")
    body: Mapped[str] = fields.Text(default="")
    status: Mapped[str] = fields.Selection(
        (
            "draft",
            "approved",
            "dry_run_logged",
            "queued_for_human_send",
            "sent",
            "failed",
            "replied",
            "bounced",
            "ooo",
            "blocked",
            "suppressed",
        ),
        default="draft",
    )
    evidence_refs_json: Mapped[list[str]] = fields.Json(default_factory=list)
    linter_errors_json: Mapped[list[str]] = fields.Json(default_factory=list)
    hitl_thread_id: Mapped[str] = fields.Char(160, default="")
    provider_message_id: Mapped[str] = fields.Char(255, index=True, default="")
    step_number: Mapped[int] = fields.Integer(default=1)
    campaign_id: Mapped[UUID | None] = fields.Many2one("mod_ai_sales_campaigns", required=False, ondelete="SET NULL")
    llm_tokens_used: Mapped[int] = fields.Integer(default=0)
    estimated_cost_usd: Mapped[Decimal] = fields.Monetary(precision=10, scale=6, default=Decimal("0"))

    lead = fields.Many2oneRel("SalesLead", back_populates="outreach_ids")


class SalesWorkflowRun(CoreBase, TenantMixin):
    """8-Stage Campaign Workflow Execution Run with forensic per-stage telemetry."""

    __tablename__ = "mod_ai_sales_workflow_runs"

    id: Mapped[UUID] = fields.Id()
    campaign_id: Mapped[UUID | None] = fields.Many2one("mod_ai_sales_campaigns", required=False, ondelete="SET NULL")
    campaign_name: Mapped[str] = fields.Char(180, default="")
    trigger_type: Mapped[str] = fields.Char(32, default="manual")
    autonomy_mode: Mapped[str] = fields.Selection(("copilot", "hybrid", "sandbox"), default="copilot")
    status: Mapped[str] = fields.Selection(
        ("queued", "running", "waiting_human", "partial", "completed", "failed"),
        default="completed",
    )
    current_stage: Mapped[int] = fields.Integer(default=1)
    discovered_count: Mapped[int] = fields.Integer(default=0)
    qualified_count: Mapped[int] = fields.Integer(default=0)
    sent_count: Mapped[int] = fields.Integer(default=0)
    handed_off_count: Mapped[int] = fields.Integer(default=0)
    skipped_duplicates: Mapped[int] = fields.Integer(default=0)
    llm_tokens_used: Mapped[int] = fields.Integer(default=0)
    estimated_cost_usd: Mapped[Decimal] = fields.Monetary(precision=10, scale=6, default=Decimal("0"))
    providers_used_json: Mapped[list[str]] = fields.Json(default_factory=list)
    steps_json: Mapped[list[dict[str, Any]]] = fields.Json(default_factory=list)
    events_json: Mapped[list[dict[str, Any]]] = fields.Json(default_factory=list)

    campaign = fields.Many2oneRel("SalesCampaign", back_populates="run_ids")


class SalesSequence(CoreBase, TenantMixin):
    """Multi-Step Follow-up Sequence (Day 0 / Day 3 / Day 7) with Reply & PDPL Auto-Stop."""

    __tablename__ = "mod_ai_sales_sequences"

    id: Mapped[UUID] = fields.Id()
    campaign_id: Mapped[UUID | None] = fields.Many2one("mod_ai_sales_campaigns", required=False, ondelete="SET NULL")
    name: Mapped[str] = fields.Char(180, required=True, default=None)
    channel: Mapped[str] = fields.Selection(("email", "linkedin", "whatsapp"), default="email")
    steps_json: Mapped[list[dict[str, Any]]] = fields.Json(default_factory=list)
    stop_on_reply: Mapped[bool] = fields.Boolean(default=True)
    stop_on_pdpl: Mapped[bool] = fields.Boolean(default=True)
    enrolled_count: Mapped[int] = fields.Integer(default=0)
    active_count: Mapped[int] = fields.Integer(default=0)
    replied_count: Mapped[int] = fields.Integer(default=0)
    is_active: Mapped[bool] = fields.Boolean(default=True)


class SalesTenantSettings(CoreBase, TenantMixin):
    """Odoo-style per-tenant Feature Flags, Pluggable Adapter Switchboard & Sending Policy."""

    __tablename__ = "mod_ai_sales_settings"

    id: Mapped[UUID] = fields.Id()
    feature_flags_json: Mapped[dict[str, Any]] = fields.Json(default_factory=dict)
    disabled_adapters_json: Mapped[list[str]] = fields.Json(default_factory=list)
    daily_email_cap: Mapped[int] = fields.Integer(default=20)
    warmup_daily_increment: Mapped[int] = fields.Integer(default=0)
    warmup_started_at: Mapped[datetime | None] = fields.Datetime(required=False)
    email_dry_run: Mapped[bool] = fields.Boolean(default=True)
    timezone_name: Mapped[str] = fields.Char(64, default="Africa/Cairo")
    sending_start_hour: Mapped[int] = fields.Integer(default=9)
    sending_end_hour: Mapped[int] = fields.Integer(default=17)
    smtp_port: Mapped[int] = fields.Integer(default=587)
    imap_host: Mapped[str] = fields.Char(180, default="")
    imap_port: Mapped[int] = fields.Integer(default=993)
    imap_user: Mapped[str] = fields.Char(180, default="")
    company_profile_json: Mapped[dict[str, Any]] = fields.Json(default_factory=dict)
    alert_settings_json: Mapped[dict[str, Any]] = fields.Json(default_factory=dict)


class SalesPDPLRecord(CoreBase, TenantMixin):
    """Database-backed PDPL Privacy, Opt-In Consent & Global Suppression Registry (FORCE RLS)."""

    __tablename__ = "mod_ai_sales_pdpl_registry"

    id: Mapped[UUID] = fields.Id()
    contact_identifier: Mapped[str] = fields.Char(255, index=True, required=True, default=None)
    channel: Mapped[str] = fields.Selection(("email", "whatsapp", "linkedin"), default="email")
    status: Mapped[str] = fields.Selection(("allowed", "suppressed"), default="suppressed")
    reason: Mapped[str] = fields.Char(240, default="")
