from __future__ import annotations

import argparse
import re
from pathlib import Path

from alembic import command

from framework.runtime.migrations import build_alembic_config

_VALID_MODULE_RE = re.compile(r"^[a-z][a-z0-9_]{1,48}$")


def scaffold_module(
    module_name: str,
    *,
    modules_dir: Path,
    title_en: str | None = None,
    title_ar: str | None = None,
    url_path: str | None = None,
) -> Path:
    """Scaffold an isolated, FORCE-RLS-ready business module with its own Alembic branch."""
    slug = module_name.strip().lower()
    if not _VALID_MODULE_RE.match(slug):
        raise ValueError(f"Invalid module name {module_name!r}; use lowercase snake_case (e.g. 'sales_crm').")

    target_dir = modules_dir / slug
    if target_dir.exists():
        raise FileExistsError(f"Module directory already exists: {target_dir}")

    clean_path = (url_path or slug.replace("_", "-")).strip().lower()
    en_title = title_en or slug.replace("_", " ").title()
    ar_title = title_ar or en_title
    table_name = f"mod_{slug}_items"
    class_prefix = "".join(part.capitalize() for part in slug.split("_"))

    (target_dir / "migrations" / "versions").mkdir(parents=True)
    (target_dir / "locales" / "ar" / "LC_MESSAGES").mkdir(parents=True)
    (target_dir / "locales" / "en" / "LC_MESSAGES").mkdir(parents=True)
    (target_dir / "templates" / slug).mkdir(parents=True)

    (target_dir / "__init__.py").write_text("from __future__ import annotations\n", encoding="utf-8")

    (target_dir / "module.toml").write_text(
        f"""name = "{slug}"
version = "0.1.0"
depends = []
permissions = ["{slug}:read", "{slug}:write"]
enabled_by_default = true

[[actions]]
id = "{slug}.items"
module = "{slug}"
path = "{clean_path}"
model = "{slug}.item"
title_key = "{slug}.title"
views = ["list", "form"]
default_view = "list"
permission = "{slug}:read"
""",
        encoding="utf-8",
    )

    (target_dir / "models.py").write_text(
        f"""from __future__ import annotations

from uuid import UUID, uuid4

from sqlalchemy import String
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from framework.runtime.db import CoreBase, TenantMixin


class {class_prefix}Item(CoreBase, TenantMixin):
    __tablename__ = "{table_name}"

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
""",
        encoding="utf-8",
    )

    (target_dir / "migrations" / "versions" / f"{slug}_0001_init.py").write_text(
        f'''"""{slug}: initial {table_name} table with FORCE RLS.

Revision ID: {slug}_0001_init
Revises:
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "{slug}_0001_init"
down_revision = None
branch_labels = ("{slug}",)
depends_on = ("0002_phase1_auth_rbac_rls",)


def upgrade() -> None:
    op.create_table(
        "{table_name}",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("org_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("name", sa.String(160), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
    )
    op.create_index("ix_{table_name}_org_id", "{table_name}", ["org_id"])
    op.execute("ALTER TABLE {table_name} ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE {table_name} FORCE ROW LEVEL SECURITY")
    op.execute("DROP POLICY IF EXISTS tenant_isolation ON {table_name}")
    op.execute(
        """
        CREATE POLICY tenant_isolation ON {table_name}
        USING (org_id = NULLIF(current_setting('app.org_id', true), '')::uuid)
        WITH CHECK (org_id = NULLIF(current_setting('app.org_id', true), '')::uuid)
        """
    )


def downgrade() -> None:
    op.execute("DROP POLICY IF EXISTS tenant_isolation ON {table_name}")
    op.drop_table("{table_name}")
''',
        encoding="utf-8",
    )

    (target_dir / "plugin.py").write_text(
        f"""from __future__ import annotations

from typing import Any

from framework.kernel.hooks import hookimpl


class {class_prefix}Plugin:
    @hookimpl
    def register_routes(self, app: Any) -> None:
        return None


def create_plugin() -> {class_prefix}Plugin:
    return {class_prefix}Plugin()
""",
        encoding="utf-8",
    )

    for loc, label in (("ar", ar_title), ("en", en_title)):
        (target_dir / "locales" / loc / "LC_MESSAGES" / "messages.po").write_text(
            f'''msgid ""
msgstr ""
"Language: {loc}\\n"
"MIME-Version: 1.0\\n"
"Content-Type: text/plain; charset=UTF-8\\n"

msgid "{slug}.title"
msgstr "{label}"
''',
            encoding="utf-8",
        )

    return target_dir


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="aifw", description="AI-First Application Platform CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    new_mod = sub.add_parser("new-module", help="Scaffold an isolated FORCE-RLS business module")
    new_mod.add_argument("name", help="Module snake_case name (e.g. sales_crm)")
    new_mod.add_argument("--title-en", default=None)
    new_mod.add_argument("--title-ar", default=None)
    new_mod.add_argument("--path", default=None, help="Odoo 18+ /app/<path> slug")
    new_mod.add_argument("--modules-dir", default="modules")

    sub.add_parser("db-upgrade", help="Run multi-branch Alembic upgrade heads (core + modules)")

    args = parser.parse_args(argv)
    if args.command == "new-module":
        created = scaffold_module(
            args.name,
            modules_dir=Path(args.modules_dir),
            title_en=args.title_en,
            title_ar=args.title_ar,
            url_path=args.path,
        )
        print(f"Scaffolded module at {created}")
        return 0

    if args.command == "db-upgrade":
        root = Path.cwd()
        alembic_cfg = build_alembic_config(root)
        command.upgrade(alembic_cfg, "heads")
        print("Upgraded all Alembic heads successfully.")
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
