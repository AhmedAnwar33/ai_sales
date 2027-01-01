"""ai_sales: commercial campaigns threading, warmup ramp, run telemetry & cost tracking.

Revision ID: ai_sales_0005_campaigns
Revises: ai_sales_0004_brain_pdpl
Create Date: 2027-01-01
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "ai_sales_0005_campaigns"
down_revision = "ai_sales_0004_brain_pdpl"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "mod_ai_sales_outreach",
        sa.Column("provider_message_id", sa.String(255), nullable=False, server_default=""),
    )
    op.create_index(
        "ix_mod_ai_sales_outreach_provider_message_id",
        "mod_ai_sales_outreach",
        ["provider_message_id"],
    )
    op.add_column(
        "mod_ai_sales_outreach",
        sa.Column("step_number", sa.Integer(), nullable=False, server_default="1"),
    )
    op.add_column(
        "mod_ai_sales_outreach",
        sa.Column(
            "campaign_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("mod_ai_sales_campaigns.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )
    op.create_index(
        "ix_mod_ai_sales_outreach_campaign_id",
        "mod_ai_sales_outreach",
        ["campaign_id"],
    )
    op.add_column(
        "mod_ai_sales_outreach",
        sa.Column("llm_tokens_used", sa.Integer(), nullable=False, server_default="0"),
    )
    op.add_column(
        "mod_ai_sales_outreach",
        sa.Column("estimated_cost_usd", sa.Numeric(10, 6), nullable=False, server_default="0"),
    )

    op.add_column(
        "mod_ai_sales_workflow_runs",
        sa.Column("sent_count", sa.Integer(), nullable=False, server_default="0"),
    )
    op.add_column(
        "mod_ai_sales_workflow_runs",
        sa.Column("handed_off_count", sa.Integer(), nullable=False, server_default="0"),
    )
    op.add_column(
        "mod_ai_sales_workflow_runs",
        sa.Column("skipped_duplicates", sa.Integer(), nullable=False, server_default="0"),
    )
    op.add_column(
        "mod_ai_sales_workflow_runs",
        sa.Column("llm_tokens_used", sa.Integer(), nullable=False, server_default="0"),
    )
    op.add_column(
        "mod_ai_sales_workflow_runs",
        sa.Column("estimated_cost_usd", sa.Numeric(10, 6), nullable=False, server_default="0"),
    )

    op.add_column(
        "mod_ai_sales_settings",
        sa.Column("warmup_daily_increment", sa.Integer(), nullable=False, server_default="0"),
    )
    op.add_column(
        "mod_ai_sales_settings",
        sa.Column("warmup_started_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("mod_ai_sales_settings", "warmup_started_at")
    op.drop_column("mod_ai_sales_settings", "warmup_daily_increment")

    for col in ("estimated_cost_usd", "llm_tokens_used", "skipped_duplicates", "handed_off_count", "sent_count"):
        op.drop_column("mod_ai_sales_workflow_runs", col)

    op.drop_index("ix_mod_ai_sales_outreach_campaign_id", table_name="mod_ai_sales_outreach")
    op.drop_index("ix_mod_ai_sales_outreach_provider_message_id", table_name="mod_ai_sales_outreach")
    for col in ("estimated_cost_usd", "llm_tokens_used", "campaign_id", "step_number", "provider_message_id"):
        op.drop_column("mod_ai_sales_outreach", col)
