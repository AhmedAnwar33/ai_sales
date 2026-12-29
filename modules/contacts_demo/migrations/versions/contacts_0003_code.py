"""contacts_demo: add smart atomic sequence code column (e.g. CNT/2026/0001).

Revision ID: contacts_0003_code
Revises: contacts_0002_relations
Create Date: 2026-12-29
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "contacts_0003_code"
down_revision = "contacts_0002_relations"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "mod_contacts_demo_contacts",
        sa.Column("code", sa.String(64), nullable=False, server_default=""),
    )
    op.create_index("ix_mod_contacts_demo_contacts_code", "mod_contacts_demo_contacts", ["code"])


def downgrade() -> None:
    op.drop_index("ix_mod_contacts_demo_contacts_code", table_name="mod_contacts_demo_contacts")
    op.drop_column("mod_contacts_demo_contacts", "code")
