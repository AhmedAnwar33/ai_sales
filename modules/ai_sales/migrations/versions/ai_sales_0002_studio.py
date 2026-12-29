"""ai_sales: 8-stage studio fields on campaigns + workflow_runs & sequences tables (FORCE RLS).

Revision ID: ai_sales_0002_studio
Revises: ai_sales_0001_init
Create Date: 2026-12-29
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "ai_sales_0002_studio"
down_revision = "ai_sales_0001_init"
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
        sa.Column("autonomy_mode", sa.String(32), nullable=False, server_default="copilot"),
    )
    op.add_column(
        "mod_ai_sales_campaigns",
        sa.Column("schedule_interval", sa.String(32), nullable=False, server_default="manual"),
    )
    op.add_column(
        "mod_ai_sales_campaigns",
        sa.Column("signal_logic", sa.String(8), nullable=False, server_default="OR"),
    )
    op.add_column(
        "mod_ai_sales_campaigns",
        sa.Column("source_website_url", sa.String(512), nullable=False, server_default=""),
    )
    op.add_column(
        "mod_ai_sales_campaigns",
        sa.Column(
            "discovery_sources_json",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
    )
    op.add_column(
        "mod_ai_sales_campaigns",
        sa.Column(
            "keywords_json",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
    )
    op.add_column(
        "mod_ai_sales_campaigns",
        sa.Column(
            "cities_json",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
    )
    op.add_column(
        "mod_ai_sales_campaigns",
        sa.Column(
            "intent_phrases_json",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
    )
    op.add_column(
        "mod_ai_sales_campaigns",
        sa.Column("is_lookalike", sa.Boolean(), nullable=False, server_default=sa.text("false")),
    )

    op.create_table(
        "mod_ai_sales_workflow_runs",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "org_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("organizations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "campaign_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("mod_ai_sales_campaigns.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("campaign_name", sa.String(180), nullable=False, server_default=""),
        sa.Column("trigger_type", sa.String(32), nullable=False, server_default="manual"),
        sa.Column("autonomy_mode", sa.String(32), nullable=False, server_default="copilot"),
        sa.Column("status", sa.String(32), nullable=False, server_default="completed"),
        sa.Column("current_stage", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("discovered_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("qualified_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column(
            "providers_used_json",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column(
            "steps_json",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column(
            "events_json",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
    )
    op.create_index("ix_mod_ai_sales_runs_org", "mod_ai_sales_workflow_runs", ["org_id", "created_at"])
    _enable_force_rls("mod_ai_sales_workflow_runs")

    op.create_table(
        "mod_ai_sales_sequences",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "org_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("organizations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "campaign_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("mod_ai_sales_campaigns.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("name", sa.String(180), nullable=False),
        sa.Column("channel", sa.String(32), nullable=False, server_default="email"),
        sa.Column(
            "steps_json",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column("stop_on_reply", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("stop_on_pdpl", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("enrolled_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("active_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("replied_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
    )
    op.create_index("ix_mod_ai_sales_seq_org", "mod_ai_sales_sequences", ["org_id"])
    _enable_force_rls("mod_ai_sales_sequences")


def downgrade() -> None:
    op.drop_table("mod_ai_sales_sequences")
    op.drop_table("mod_ai_sales_workflow_runs")
    for col in (
        "is_lookalike",
        "intent_phrases_json",
        "cities_json",
        "keywords_json",
        "discovery_sources_json",
        "source_website_url",
        "signal_logic",
        "schedule_interval",
        "autonomy_mode",
    ):
        op.drop_column("mod_ai_sales_campaigns", col)
