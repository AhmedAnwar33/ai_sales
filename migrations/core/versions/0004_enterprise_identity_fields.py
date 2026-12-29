"""Core Migration 0004: Enterprise identity fields for organizations, users, and memberships.

Revision ID: 0004_enterprise_identity_fields
Revises: 0003_phase4_ai_engine
Create Date: 2026-12-29
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0004_enterprise_identity_fields"
down_revision = "0003_phase4_ai_engine"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Organizations enterprise fields
    op.add_column("organizations", sa.Column("timezone", sa.String(64), nullable=False, server_default="Africa/Cairo"))
    op.add_column("organizations", sa.Column("currency", sa.String(8), nullable=False, server_default="EGP"))
    op.add_column("organizations", sa.Column("logo_url", sa.String(512), nullable=False, server_default=""))
    op.add_column("organizations", sa.Column("domain", sa.String(255), nullable=False, server_default=""))
    op.add_column("organizations", sa.Column("max_users", sa.Integer(), nullable=False, server_default="25"))
    op.add_column(
        "organizations",
        sa.Column("ai_monthly_budget_usd", sa.Numeric(10, 2), nullable=False, server_default="20.00"),
    )
    op.add_column(
        "organizations",
        sa.Column("settings_json", postgresql.JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")),
    )

    # Users enterprise fields
    op.add_column("users", sa.Column("phone", sa.String(64), nullable=False, server_default=""))
    op.add_column("users", sa.Column("avatar_url", sa.String(512), nullable=False, server_default=""))
    op.add_column("users", sa.Column("timezone", sa.String(64), nullable=False, server_default="Africa/Cairo"))
    op.add_column(
        "users",
        sa.Column(
            "default_org_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("organizations.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )
    op.add_column("users", sa.Column("email_verified_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("users", sa.Column("mfa_enabled", sa.Boolean(), nullable=False, server_default=sa.text("false")))

    # Memberships enterprise fields
    op.add_column("memberships", sa.Column("job_title", sa.String(120), nullable=False, server_default=""))
    op.add_column("memberships", sa.Column("department", sa.String(120), nullable=False, server_default=""))
    op.add_column(
        "memberships",
        sa.Column(
            "invited_by_user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )
    op.add_column(
        "memberships",
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
    )


def downgrade() -> None:
    op.drop_column("memberships", "updated_at")
    op.drop_column("memberships", "invited_by_user_id")
    op.drop_column("memberships", "department")
    op.drop_column("memberships", "job_title")

    op.drop_column("users", "mfa_enabled")
    op.drop_column("users", "email_verified_at")
    op.drop_column("users", "default_org_id")
    op.drop_column("users", "timezone")
    op.drop_column("users", "avatar_url")
    op.drop_column("users", "phone")

    op.drop_column("organizations", "settings_json")
    op.drop_column("organizations", "ai_monthly_budget_usd")
    op.drop_column("organizations", "max_users")
    op.drop_column("organizations", "domain")
    op.drop_column("organizations", "logo_url")
    op.drop_column("organizations", "currency")
    op.drop_column("organizations", "timezone")
