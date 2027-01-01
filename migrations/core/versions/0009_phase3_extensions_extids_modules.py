"""Phase 3 Core Platform: Cross-Module Extensions, External IDs (`ir.model.data`) & Module Lifecycle States.

Revision ID: 0009_phase3_ext_data_modules
Revises: 0008_v18_user_ui_prefs
Create Date: 2027-01-01
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0009_phase3_ext_data_modules"
down_revision = "0008_v18_user_ui_prefs"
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
    # 1) Cross-module model extensions (tenant-scoped, FORCE RLS)
    op.create_table(
        "core_model_extensions",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("org_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("model_name", sa.String(120), nullable=False),
        sa.Column("record_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("extension_module", sa.String(80), nullable=False),
        sa.Column("extra_values_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.UniqueConstraint(
            "org_id",
            "model_name",
            "record_id",
            "extension_module",
            name="uq_core_model_extensions_record_mod",
        ),
    )
    op.create_index("ix_core_model_extensions_org_id", "core_model_extensions", ["org_id"])
    op.create_index("ix_core_model_extensions_model_name", "core_model_extensions", ["model_name"])
    op.create_index("ix_core_model_extensions_record_id", "core_model_extensions", ["record_id"])
    op.create_index("ix_core_model_extensions_extension_module", "core_model_extensions", ["extension_module"])
    _enable_force_rls("core_model_extensions")

    # 2) Stable module external IDs (`ir.model.data` replacement, tenant-scoped, FORCE RLS)
    op.create_table(
        "core_external_ids",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("org_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("module", sa.String(80), nullable=False),
        sa.Column("xml_id", sa.String(160), nullable=False),
        sa.Column("model_name", sa.String(120), nullable=False),
        sa.Column("record_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("noupdate", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("is_demo", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.UniqueConstraint("org_id", "module", "xml_id", name="uq_core_external_ids_org_mod_xmlid"),
    )
    op.create_index("ix_core_external_ids_org_id", "core_external_ids", ["org_id"])
    op.create_index("ix_core_external_ids_module", "core_external_ids", ["module"])
    op.create_index("ix_core_external_ids_model_name", "core_external_ids", ["model_name"])
    op.create_index("ix_core_external_ids_record_id", "core_external_ids", ["record_id"])
    _enable_force_rls("core_external_ids")

    # 3) Database-wide module installation state registry (global table alongside alembic_version)
    op.create_table(
        "core_module_states",
        sa.Column("name", sa.String(80), primary_key=True),
        sa.Column("version", sa.String(32), nullable=False, server_default="0.1.0"),
        sa.Column("state", sa.String(24), nullable=False, server_default="uninstalled"),
        sa.Column("depends_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("installed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
    )


def downgrade() -> None:
    op.drop_table("core_module_states")
    op.execute("DROP POLICY IF EXISTS tenant_isolation ON core_external_ids")
    op.drop_table("core_external_ids")
    op.execute("DROP POLICY IF EXISTS tenant_isolation ON core_model_extensions")
    op.drop_table("core_model_extensions")
