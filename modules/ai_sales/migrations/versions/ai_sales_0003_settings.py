"""ai_sales: per-campaign 8-stage workflow_config_json + tenant settings table (FORCE RLS).

Revision ID: ai_sales_0003_settings
Revises: ai_sales_0002_studio
Create Date: 2026-12-29
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "ai_sales_0003_settings"
down_revision = "ai_sales_0002_studio"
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
    op.add_column(
        "mod_ai_sales_campaigns",
        sa.Column(
            "workflow_config_json",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
    )

    op.create_table(
        "mod_ai_sales_settings",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "org_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("organizations.id", ondelete="CASCADE"),
            nullable=False,
            unique=True,
        ),
        sa.Column(
            "feature_flags_json",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column(
            "disabled_adapters_json",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column("daily_email_cap", sa.Integer(), nullable=False, server_default="20"),
        sa.Column("email_dry_run", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("timezone_name", sa.String(64), nullable=False, server_default="Africa/Cairo"),
        sa.Column("sending_start_hour", sa.Integer(), nullable=False, server_default="9"),
        sa.Column("sending_end_hour", sa.Integer(), nullable=False, server_default="17"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
    )
    op.create_index("ix_mod_ai_sales_settings_org", "mod_ai_sales_settings", ["org_id"])
    _enable_force_rls("mod_ai_sales_settings")


def downgrade() -> None:
    op.drop_table("mod_ai_sales_settings")
    op.drop_column("mod_ai_sales_campaigns", "workflow_config_json")
