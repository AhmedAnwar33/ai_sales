"""P2 Core Platform: Smart Atomic Sequences & Saved Favorite Filters (FORCE RLS).

Revision ID: 0006_p2_sequences_and_filters
Revises: 0005_p1_chatter_automation
Create Date: 2026-12-29
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0006_p2_sequences_and_filters"
down_revision = "0005_p1_chatter_automation"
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
    op.create_table(
        "core_sequences",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("org_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False),
        sa.Column("code", sa.String(64), nullable=False),
        sa.Column("name", sa.String(160), nullable=False, server_default=""),
        sa.Column("prefix", sa.String(32), nullable=False, server_default="REC/"),
        sa.Column("suffix", sa.String(32), nullable=False, server_default=""),
        sa.Column("padding", sa.Integer(), nullable=False, server_default="4"),
        sa.Column("next_number", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("step", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("use_year", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.UniqueConstraint("org_id", "code", name="uq_core_sequences_org_code"),
    )
    op.create_index("ix_core_sequences_org_code", "core_sequences", ["org_id", "code"])
    _enable_force_rls("core_sequences")

    op.create_table(
        "core_saved_filters",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("org_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False),
        sa.Column("action_id", sa.String(120), nullable=False),
        sa.Column("name", sa.String(160), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=True),
        sa.Column("is_shared", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("is_default", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("query_params_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
    )
    op.create_index("ix_core_saved_filters_org_action", "core_saved_filters", ["org_id", "action_id"])
    _enable_force_rls("core_saved_filters")


def downgrade() -> None:
    for tbl in ("core_saved_filters", "core_sequences"):
        op.execute(f"DROP POLICY IF EXISTS tenant_isolation ON {tbl}")
        op.drop_table(tbl)
