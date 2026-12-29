"""ai_sales: initial 4 FORCE-RLS B2B Autonomous Sales tables (campaigns, leads, decision_makers, outreach).

Revision ID: ai_sales_0001_init
Revises:
Create Date: 2026-12-29
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "ai_sales_0001_init"
down_revision = None
branch_labels = ("ai_sales",)
depends_on = ("0006_p2_sequences_and_filters",)


def _enable_force_rls(table_name: str) -> None:
    op.execute(f"ALTER TABLE {table_name} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {table_name} FORCE ROW LEVEL SECURITY")
    op.execute(f"DROP POLICY IF EXISTS tenant_isolation ON {table_name}")
    op.execute(
        f"""
        CREATE POLICY tenant_isolation ON {table_name}
        USING (org_id = NULLIF(current_setting('app.org_id', true), '')::uuid)
        WITH CHECK (org_id = NULLIF(current_setting('app.org_id', true), '')::uuid)
        """
    )


def upgrade() -> None:
    op.create_table(
        "mod_ai_sales_campaigns",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("org_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False),
        sa.Column("code", sa.String(64), nullable=False, server_default=""),
        sa.Column("name", sa.String(180), nullable=False),
        sa.Column("sector", sa.String(64), nullable=False, server_default="construction"),
        sa.Column("country", sa.String(8), nullable=False, server_default="EG"),
        sa.Column("city", sa.String(80), nullable=False, server_default="Cairo"),
        sa.Column("min_employees", sa.Integer(), nullable=False, server_default="20"),
        sa.Column("max_employees", sa.Integer(), nullable=False, server_default="500"),
        sa.Column("target_roles_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("pain_points_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("required_signals_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("excluded_signals_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("generated_queries_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
    )
    op.create_index("ix_mod_ai_sales_campaigns_org", "mod_ai_sales_campaigns", ["org_id"])
    _enable_force_rls("mod_ai_sales_campaigns")

    op.create_table(
        "mod_ai_sales_leads",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("org_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False),
        sa.Column("code", sa.String(64), nullable=False, server_default=""),
        sa.Column("campaign_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("mod_ai_sales_campaigns.id", ondelete="SET NULL"), nullable=True),
        sa.Column("company_name", sa.String(180), nullable=False),
        sa.Column("domain", sa.String(180), nullable=False, server_default=""),
        sa.Column("sector", sa.String(64), nullable=False, server_default="construction"),
        sa.Column("country", sa.String(8), nullable=False, server_default="EG"),
        sa.Column("city", sa.String(80), nullable=False, server_default="Cairo"),
        sa.Column("estimated_employees", sa.Integer(), nullable=False, server_default="50"),
        sa.Column("branch_count", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("current_erp", sa.String(120), nullable=False, server_default="Excel / Manual"),
        sa.Column("source_provider", sa.String(64), nullable=False, server_default="manual"),
        sa.Column("source_url", sa.String(512), nullable=False, server_default=""),
        sa.Column("stage", sa.String(32), nullable=False, server_default="discovered"),
        sa.Column("temperature", sa.String(32), nullable=False, server_default="cold"),
        sa.Column("company_fit_pct", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("buying_intent_pct", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("contact_confidence_pct", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("total_score", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("signals_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("hard_filter_failures_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("suppressed", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("suppression_reason", sa.String(160), nullable=False, server_default=""),
        sa.Column("handoff_summary", sa.Text(), nullable=False, server_default=""),
        sa.Column("odoo_lead_id", sa.String(64), nullable=False, server_default=""),
        sa.Column("owner_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("notes", sa.Text(), nullable=False, server_default=""),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
    )
    op.create_index("ix_mod_ai_sales_leads_org_stage", "mod_ai_sales_leads", ["org_id", "stage"])
    op.create_index("ix_mod_ai_sales_leads_domain", "mod_ai_sales_leads", ["domain"])
    _enable_force_rls("mod_ai_sales_leads")

    op.create_table(
        "mod_ai_sales_decision_makers",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("org_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False),
        sa.Column("lead_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("mod_ai_sales_leads.id", ondelete="CASCADE"), nullable=False),
        sa.Column("full_name", sa.String(160), nullable=False),
        sa.Column("job_title", sa.String(120), nullable=False, server_default=""),
        sa.Column("official_email", sa.String(255), nullable=False, server_default=""),
        sa.Column("phone", sa.String(64), nullable=False, server_default=""),
        sa.Column("linkedin_url", sa.String(512), nullable=False, server_default=""),
        sa.Column("employer_raw", sa.String(180), nullable=False, server_default=""),
        sa.Column("employer_domain", sa.String(180), nullable=False, server_default=""),
        sa.Column("domain_anchored", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("verification_status", sa.String(32), nullable=False, server_default="guess"),
        sa.Column("confidence", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("rejection_reason", sa.String(180), nullable=False, server_default=""),
        sa.Column("whatsapp_opt_in", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
    )
    op.create_index("ix_mod_ai_sales_dms_lead", "mod_ai_sales_decision_makers", ["org_id", "lead_id"])
    _enable_force_rls("mod_ai_sales_decision_makers")

    op.create_table(
        "mod_ai_sales_outreach",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("org_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False),
        sa.Column("lead_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("mod_ai_sales_leads.id", ondelete="CASCADE"), nullable=False),
        sa.Column("direction", sa.String(16), nullable=False, server_default="outbound"),
        sa.Column("channel", sa.String(24), nullable=False, server_default="email"),
        sa.Column("subject", sa.String(220), nullable=False, server_default=""),
        sa.Column("body", sa.Text(), nullable=False, server_default=""),
        sa.Column("status", sa.String(24), nullable=False, server_default="draft"),
        sa.Column("evidence_refs_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("linter_errors_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("hitl_thread_id", sa.String(160), nullable=False, server_default=""),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
    )
    op.create_index("ix_mod_ai_sales_outreach_lead", "mod_ai_sales_outreach", ["org_id", "lead_id"])
    _enable_force_rls("mod_ai_sales_outreach")


def downgrade() -> None:
    for tbl in (
        "mod_ai_sales_outreach",
        "mod_ai_sales_decision_makers",
        "mod_ai_sales_leads",
        "mod_ai_sales_campaigns",
    ):
        op.execute(f"DROP POLICY IF EXISTS tenant_isolation ON {tbl}")
        op.drop_table(tbl)
