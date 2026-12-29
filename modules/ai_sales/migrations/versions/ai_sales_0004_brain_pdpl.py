"""ai_sales: company profile, alerts, IMAP/SMTP DB fields, approvals & PDPL registry (FORCE RLS).

Revision ID: ai_sales_0004_brain_pdpl
Revises: ai_sales_0003_settings
Create Date: 2026-12-29
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "ai_sales_0004_brain_pdpl"
down_revision = "ai_sales_0003_settings"
branch_labels = None
depends_on = None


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
    op.add_column("mod_ai_sales_leads", sa.Column("expected_revenue", sa.Integer(), nullable=False, server_default="15000"))
    op.add_column("mod_ai_sales_leads", sa.Column("approval_status", sa.String(32), nullable=False, server_default="none"))
    op.add_column("mod_ai_sales_leads", sa.Column("approval_note", sa.Text(), nullable=False, server_default=""))

    op.add_column("mod_ai_sales_settings", sa.Column("smtp_port", sa.Integer(), nullable=False, server_default="587"))
    op.add_column("mod_ai_sales_settings", sa.Column("imap_host", sa.String(180), nullable=False, server_default=""))
    op.add_column("mod_ai_sales_settings", sa.Column("imap_port", sa.Integer(), nullable=False, server_default="993"))
    op.add_column("mod_ai_sales_settings", sa.Column("imap_user", sa.String(180), nullable=False, server_default=""))
    op.add_column(
        "mod_ai_sales_settings",
        sa.Column(
            "company_profile_json",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
    )
    op.add_column(
        "mod_ai_sales_settings",
        sa.Column(
            "alert_settings_json",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
    )

    op.create_table(
        "mod_ai_sales_pdpl_registry",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "org_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("organizations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("contact_identifier", sa.String(255), nullable=False),
        sa.Column("channel", sa.String(32), nullable=False, server_default="email"),
        sa.Column("status", sa.String(32), nullable=False, server_default="suppressed"),
        sa.Column("reason", sa.String(240), nullable=False, server_default=""),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
    )
    op.create_index("ix_mod_ai_sales_pdpl_org_contact", "mod_ai_sales_pdpl_registry", ["org_id", "contact_identifier"])
    _enable_force_rls("mod_ai_sales_pdpl_registry")


def downgrade() -> None:
    op.drop_table("mod_ai_sales_pdpl_registry")
    for col in ("alert_settings_json", "company_profile_json", "imap_user", "imap_port", "imap_host", "smtp_port"):
        op.drop_column("mod_ai_sales_settings", col)
    for col in ("approval_note", "approval_status", "expected_revenue"):
        op.drop_column("mod_ai_sales_leads", col)
