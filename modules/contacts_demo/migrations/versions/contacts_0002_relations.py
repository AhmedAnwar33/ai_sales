"""contacts_demo: add Many2one owner_id, One2many activities, and Many2many tags with FORCE RLS.

Revision ID: contacts_0002_relations
Revises: contacts_0001_init
Create Date: 2026-12-29
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "contacts_0002_relations"
down_revision = "contacts_0001_init"
branch_labels = None
depends_on = None

NEW_RLS_TABLES = (
    "mod_contacts_demo_tags",
    "mod_contacts_demo_contact_tags",
    "mod_contacts_demo_activities",
)


def upgrade() -> None:
    op.add_column(
        "mod_contacts_demo_contacts",
        sa.Column(
            "owner_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )
    op.create_index("ix_mod_contacts_demo_owner_id", "mod_contacts_demo_contacts", ["owner_id"])

    op.create_table(
        "mod_contacts_demo_tags",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("org_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("name", sa.String(64), nullable=False),
        sa.Column("color", sa.String(24), nullable=False, server_default="blue"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.UniqueConstraint("org_id", "name", name="uq_contacts_tag_org_name"),
    )
    op.create_index("ix_mod_contacts_demo_tags_org_id", "mod_contacts_demo_tags", ["org_id"])

    op.create_table(
        "mod_contacts_demo_contact_tags",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("org_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column(
            "contact_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("mod_contacts_demo_contacts.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "tag_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("mod_contacts_demo_tags.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.UniqueConstraint("contact_id", "tag_id", name="uq_contact_tag_pair"),
    )
    op.create_index("ix_mod_contacts_demo_contact_tags_org_id", "mod_contacts_demo_contact_tags", ["org_id"])
    op.create_index("ix_mod_contacts_demo_contact_tags_cid", "mod_contacts_demo_contact_tags", ["contact_id"])

    op.create_table(
        "mod_contacts_demo_activities",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("org_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column(
            "contact_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("mod_contacts_demo_contacts.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("activity_type", sa.String(32), nullable=False, server_default="call"),
        sa.Column("summary", sa.String(255), nullable=False),
        sa.Column("is_done", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
    )
    op.create_index("ix_mod_contacts_demo_activities_org_id", "mod_contacts_demo_activities", ["org_id"])
    op.create_index("ix_mod_contacts_demo_activities_cid", "mod_contacts_demo_activities", ["contact_id"])

    for tbl in NEW_RLS_TABLES:
        op.execute(f"ALTER TABLE {tbl} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {tbl} FORCE ROW LEVEL SECURITY")
        op.execute(f"DROP POLICY IF EXISTS tenant_isolation ON {tbl}")
        op.execute(
            f"""
            CREATE POLICY tenant_isolation ON {tbl}
            USING (org_id = NULLIF(current_setting('app.org_id', true), '')::uuid)
            WITH CHECK (org_id = NULLIF(current_setting('app.org_id', true), '')::uuid)
            """
        )


def downgrade() -> None:
    for tbl in reversed(NEW_RLS_TABLES):
        op.execute(f"DROP POLICY IF EXISTS tenant_isolation ON {tbl}")
        op.drop_table(tbl)
    op.drop_column("mod_contacts_demo_contacts", "owner_id")
