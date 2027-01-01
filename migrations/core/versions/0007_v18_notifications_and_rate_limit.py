"""v1.8.0 Core Platform: In-App Notifications (`core_notifications` FORCE RLS) & Multi-Worker Login Rate Limit (`auth_login_attempts`).

Revision ID: 0007_v18_notif_rate_limit
Revises: 0006_p2_sequences_and_filters
Create Date: 2027-01-01
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0007_v18_notif_rate_limit"
down_revision = "0006_p2_sequences_and_filters"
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
        "core_notifications",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("org_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("kind", sa.String(24), nullable=False, server_default="info"),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("body", sa.Text(), nullable=False, server_default=""),
        sa.Column("link_url", sa.String(320), nullable=False, server_default=""),
        sa.Column("source_event", sa.String(120), nullable=False, server_default=""),
        sa.Column("is_read", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("read_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
    )
    op.create_index("ix_core_notifications_org_id", "core_notifications", ["org_id"])
    op.create_index(
        "ix_core_notifications_user_read",
        "core_notifications",
        ["org_id", "user_id", "is_read", "created_at"],
    )
    _enable_force_rls("core_notifications")

    op.create_table(
        "auth_login_attempts",
        sa.Column("bucket_key", sa.String(255), primary_key=True),
        sa.Column("fail_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("window_started_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("locked_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
    )


def downgrade() -> None:
    op.drop_table("auth_login_attempts")
    op.execute("DROP POLICY IF EXISTS tenant_isolation ON core_notifications")
    op.drop_table("core_notifications")
