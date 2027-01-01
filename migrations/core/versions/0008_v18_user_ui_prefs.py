"""v1.8.1 Core Platform: Server-Side User UI & Theme Preferences (`users.ui_preferences_json`).

Revision ID: 0008_v18_user_ui_prefs
Revises: 0007_v18_notif_rate_limit
Create Date: 2027-01-01
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0008_v18_user_ui_prefs"
down_revision = "0007_v18_notif_rate_limit"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "users",
        sa.Column(
            "ui_preferences_json",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
    )


def downgrade() -> None:
    op.drop_column("users", "ui_preferences_json")
