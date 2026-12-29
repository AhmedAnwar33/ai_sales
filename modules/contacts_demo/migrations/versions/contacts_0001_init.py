"""contacts_demo: initial mod_contacts_demo_contacts table with FORCE RLS.

Revision ID: contacts_0001_init
Revises:
Create Date: 2026-12-29
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "contacts_0001_init"
down_revision = None
branch_labels = ("contacts_demo",)
depends_on = ("0002_phase1_auth_rbac_rls",)


def upgrade() -> None:
    op.create_table(
        "mod_contacts_demo_contacts",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("org_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("full_name", sa.String(160), nullable=False),
        sa.Column("email", sa.String(255), nullable=False),
        sa.Column("phone", sa.String(64), nullable=False, server_default=""),
        sa.Column("company", sa.String(160), nullable=False, server_default=""),
        sa.Column("stage", sa.String(32), nullable=False, server_default="lead"),
        sa.Column("notes", sa.Text(), nullable=False, server_default=""),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
    )
    op.create_index("ix_mod_contacts_demo_org_id", "mod_contacts_demo_contacts", ["org_id"])
    op.create_index("ix_mod_contacts_demo_email", "mod_contacts_demo_contacts", ["email"])

    op.execute("ALTER TABLE mod_contacts_demo_contacts ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE mod_contacts_demo_contacts FORCE ROW LEVEL SECURITY")
    op.execute("DROP POLICY IF EXISTS tenant_isolation ON mod_contacts_demo_contacts")
    op.execute(
        """
        CREATE POLICY tenant_isolation ON mod_contacts_demo_contacts
        USING (org_id = NULLIF(current_setting('app.org_id', true), '')::uuid)
        WITH CHECK (org_id = NULLIF(current_setting('app.org_id', true), '')::uuid)
        """
    )


def downgrade() -> None:
    op.execute("DROP POLICY IF EXISTS tenant_isolation ON mod_contacts_demo_contacts")
    op.drop_table("mod_contacts_demo_contacts")
