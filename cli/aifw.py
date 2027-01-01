from __future__ import annotations

import argparse
import asyncio
import os
import re
from pathlib import Path
from typing import Any

from alembic import command
from alembic.script import ScriptDirectory
from sqlalchemy import text

from framework.kernel import PLATFORM_VERSION
from framework.kernel.loader import discover_manifests
from framework.runtime.config import Settings, get_settings
from framework.runtime.db import make_async_engine, make_session_factory
from framework.runtime.db_manager import (
    backup_platform_database,
    create_platform_database,
    drop_platform_database,
    ensure_runtime_role_grants,
    hash_master_password,
    list_platform_databases,
    restore_platform_database,
    verify_master_password,
)
from framework.runtime.migrations import build_alembic_config
from framework.runtime.module_lifecycle import ModuleLifecycleService
from framework.security.service import AuthService

_VALID_MODULE_RE = re.compile(r"^[a-z][a-z0-9_]{1,48}$")
_REPO_ROOT = Path(__file__).resolve().parent.parent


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
views = ["list", "kanban", "form"]
default_view = "list"
permission = "{slug}:read"
""",
        encoding="utf-8",
    )

    (target_dir / "models.py").write_text(
        f"""from __future__ import annotations

from uuid import UUID

from sqlalchemy.orm import Mapped

from framework.runtime import fields
from framework.runtime.db import CoreBase, TenantMixin


class {class_prefix}Item(CoreBase, TenantMixin):
    __tablename__ = "{table_name}"

    id: Mapped[UUID] = fields.Id()
    name: Mapped[str] = fields.Char(160, required=True, default=None)
    stage: Mapped[str] = fields.Selection(("draft", "active", "done"), default="draft")
    notes: Mapped[str] = fields.Text(default="")
""",
        encoding="utf-8",
    )

    (target_dir / "views.py").write_text(
        f"""from __future__ import annotations

from framework.kernel.views import (
    ChoiceOption,
    ColumnDef,
    Field,
    FieldGroup,
    FormView,
    KanbanView,
    ListView,
    NotebookTab,
)

_STAGES = [
    ChoiceOption("draft", "مسودة", "Draft", icon="ti-sparkles", color="blue"),
    ChoiceOption("active", "نشط", "Active", icon="ti-bolt", color="odoo"),
    ChoiceOption("done", "مكتمل", "Done", icon="ti-circle-check", color="emerald"),
]


def build_item_form_view() -> FormView:
    return FormView(
        id="{slug}.item_form",
        action_id="{slug}.items",
        model="{slug}.item",
        back_url="/app/{clean_path}",
        title_field="name",
        title_placeholder="{ar_title}...",
        title_placeholder_en="{en_title}...",
        statusbar=Field(name="stage", label="الحالة", label_en="Stage", widget="statusbar", choices=list(_STAGES)),
        groups=[
            FieldGroup(fields=[Field("name", label="الاسم", label_en="Name", widget="char", required=True)])
        ],
        notebook=[
            NotebookTab(
                id="notes",
                label="ملاحظات",
                label_en="Notes",
                icon="ti-notes",
                fields=[Field("notes", label="ملاحظات", label_en="Notes", widget="textarea")],
            )
        ],
    )


def build_item_list_view() -> ListView:
    return ListView(
        id="{slug}.item_list",
        action_id="{slug}.items",
        model="{slug}.item",
        record_url_template="/app/{clean_path}/{{id}}",
        create_url="/app/{clean_path}/new",
        filter_field="stage",
        filters=list(_STAGES),
        columns=[
            ColumnDef("name", "الاسم", "Name", widget="link"),
            ColumnDef("stage", "الحالة", "Stage", widget="badge"),
        ],
    )


def build_item_kanban_view() -> KanbanView:
    return KanbanView(
        id="{slug}.item_kanban",
        action_id="{slug}.items",
        model="{slug}.item",
        group_by_field="stage",
        title_field="name",
        record_url_template="/app/{clean_path}/{{id}}",
        create_url="/app/{clean_path}/new",
        stages=list(_STAGES),
        draggable=True,
    )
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

from .views import build_item_form_view, build_item_kanban_view, build_item_list_view


class {class_prefix}Plugin:
    @hookimpl
    def register_routes(self, app: Any) -> None:
        return None

    @hookimpl
    def register_views(self, registry: Any) -> None:
        registry.register(build_item_form_view())
        registry.register_list(build_item_list_view())
        registry.register_kanban(build_item_kanban_view())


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


async def bootstrap_organization_cli(
    *,
    org_slug: str,
    org_name: str,
    admin_email: str,
    admin_name: str,
    admin_password: str,
    default_locale: str = "ar",
    cfg: Settings | None = None,
) -> dict[str, Any]:
    """Provision the first tenant organization and tenant_admin user from the CLI."""
    active_cfg = cfg or get_settings()
    engine = make_async_engine(cfg=active_cfg)
    try:
        sf = make_session_factory(engine)
        auth = AuthService(sf, cfg=active_cfg)
        return await auth.bootstrap_organization(
            org_slug=org_slug,
            org_name=org_name,
            admin_email=admin_email,
            admin_name=admin_name,
            admin_password=admin_password,
            default_locale=default_locale,
        )
    finally:
        await engine.dispose()


async def run_pilot_check(cfg: Settings | None = None) -> dict[str, Any]:
    """Inspect live PostgreSQL, pgvector, Alembic heads, FORCE RLS, and demo readiness."""
    active_cfg = cfg or get_settings()
    addons_paths = active_cfg.resolve_addons_paths(_REPO_ROOT)
    manifests = discover_manifests(addons_paths)
    alembic_cfg = build_alembic_config(_REPO_ROOT, addons_paths=addons_paths)
    script_dir = ScriptDirectory.from_config(alembic_cfg)
    expected_heads = sorted(script_dir.get_heads())

    engine = make_async_engine(cfg=active_cfg)
    try:
        async with engine.connect() as conn:
            pg_ver = str((await conn.execute(text("SELECT version()"))).scalar_one())
            has_vec = bool(
                (await conn.execute(text("SELECT EXISTS(SELECT 1 FROM pg_extension WHERE extname='vector')"))).scalar_one()
            )
            role_row = (
                await conn.execute(
                    text("SELECT current_user, rolbypassrls, rolsuper FROM pg_roles WHERE rolname = current_user")
                )
            ).one()
            applied_revs = sorted(
                str(r[0]) for r in (await conn.execute(text("SELECT version_num FROM alembic_version"))).all()
            )
            rls_tables = int(
                (
                    await conn.execute(
                        text(
                            "SELECT count(*) FROM pg_tables t "
                            "JOIN pg_class c ON c.relname = t.tablename AND c.relnamespace = 'public'::regnamespace "
                            "WHERE t.schemaname = 'public' AND t.rowsecurity AND c.relforcerowsecurity"
                        )
                    )
                ).scalar_one()
            )
            orgs = int((await conn.execute(text("SELECT count(*) FROM organizations"))).scalar_one())
            users = int((await conn.execute(text("SELECT count(*) FROM users"))).scalar_one())
    finally:
        await engine.dispose()

    applied_ancestors = (
        {r.revision for r in script_dir.iterate_revisions(tuple(applied_revs), "base")} if applied_revs else set()
    )
    missing_heads = sorted(set(expected_heads) - applied_ancestors)

    return {
        "version": PLATFORM_VERSION,
        "config_file": active_cfg.config_file or "(env/.env)",
        "app_env": active_cfg.app_env,
        "http_bind": f"{active_cfg.app_host}:{active_cfg.app_port}",
        "addons_paths": [str(p) for p in addons_paths],
        "modules": sorted(manifests.keys()),
        "postgres_version": pg_ver.split(",")[0],
        "pgvector_installed": has_vec,
        "runtime_role": str(role_row[0]),
        "runtime_role_bypassrls": bool(role_row[1]),
        "runtime_role_super": bool(role_row[2]),
        "alembic_heads_expected": expected_heads,
        "alembic_heads_applied": applied_revs,
        "alembic_missing_heads": missing_heads,
        "alembic_up_to_date": len(missing_heads) == 0,
        "force_rls_table_count": rls_tables,
        "organizations_count": orgs,
        "users_count": users,
    }


def _apply_config_flag(config_path: str | None, db_name: str | None = None) -> None:
    if config_path:
        resolved = str(Path(config_path).expanduser().resolve())
        os.environ["AIFW_CONFIG"] = resolved
    if db_name:
        os.environ["AIFW_DB_NAME"] = db_name.strip().lower()


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="aifw", description="AI-First Application Platform CLI")
    parser.add_argument(
        "-c",
        "--config",
        default=None,
        help="Path to Odoo-style `[options]` configuration file (e.g. aifw.conf)",
    )
    parser.add_argument(
        "-d",
        "--database",
        default=None,
        help="Target PostgreSQL database name (Odoo-style `-d mydb`, overrides db_name in aifw.conf)",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    new_mod = sub.add_parser("new-module", help="Scaffold an isolated FORCE-RLS business module")
    new_mod.add_argument("name", help="Module snake_case name (e.g. sales_crm)")
    new_mod.add_argument("--title-en", default=None)
    new_mod.add_argument("--title-ar", default=None)
    new_mod.add_argument("--path", default=None, help="Odoo 18+ /app/<path> slug")
    new_mod.add_argument("--modules-dir", default="modules")

    sub.add_parser("db-upgrade", help="Run multi-branch Alembic upgrade heads (core + addons_path)")
    sub.add_parser("db-list", help="List AI-First Platform databases in PostgreSQL (Odoo-style)")

    db_create = sub.add_parser("db-create", help="Create & initialize a fresh PostgreSQL DB (pgvector + RLS + migrations)")
    db_create.add_argument("name", nargs="?", default=None, help="New database name (or pass global -d <name>)")
    demo_grp = db_create.add_mutually_exclusive_group()
    demo_grp.add_argument("--with-demo", action="store_true", help="Load full demo data immediately after creation")
    demo_grp.add_argument("--no-demo", action="store_true", help="Create clean DB without demo data")
    db_create.add_argument("--org-slug", default="demo")
    db_create.add_argument("--org-name", default="شركة النيل الذكية للتقنية")
    db_create.add_argument("--admin-email", default="admin@demo.local")
    db_create.add_argument("--admin-name", default="Administrator")
    db_create.add_argument("--admin-password", default="Admin#2026")

    db_drop = sub.add_parser("db-drop", help="Drop a standby PostgreSQL database (protected by admin_passwd)")
    db_drop.add_argument("name", nargs="?", default=None, help="Database name to drop (or pass -d <name>)")
    db_drop.add_argument("--master-password", required=True, help="Master admin_passwd from aifw.conf")

    db_backup = sub.add_parser("db-backup", help="Create a PostgreSQL pg_dump custom backup (protected by admin_passwd)")
    db_backup.add_argument("name", nargs="?", default=None, help="Database name (defaults to active db_name)")
    db_backup.add_argument("-o", "--output", default=None, help="Output .dump file path (defaults to backups/<db>_<ts>.dump)")
    db_backup.add_argument("--master-password", required=True, help="Master admin_passwd from aifw.conf")

    db_restore = sub.add_parser("db-restore", help="Restore a .dump backup into a fresh PostgreSQL database")
    db_restore.add_argument("name", help="New target database name to create & restore into")
    db_restore.add_argument("-f", "--file", required=True, help="Path to .dump backup file")
    db_restore.add_argument("--master-password", required=True, help="Master admin_passwd from aifw.conf")

    srv = sub.add_parser("server", help="Start the FastAPI web server using aifw.conf / env settings")
    srv.add_argument("--host", default=None, help="Override http_interface/app_host")
    srv.add_argument("--port", type=int, default=None, help="Override http_port/app_port")
    srv.add_argument("--reload", action="store_true", help="Enable Uvicorn auto-reload (development)")

    seed_cmd = sub.add_parser("seed-demo", help="Idempotently seed rich local demo data (orgs, users, leads, contacts, RAG, HITL)")
    seed_cmd.add_argument("--org-slug", default="demo")

    sub.add_parser("pilot-check", help="Verify live DB, pgvector, FORCE RLS, Alembic heads & modules")

    shell_cmd = sub.add_parser("shell", help="Interactive developer shell (Odoo-style `odoo-bin shell`)")
    shell_cmd.add_argument("-e", "--eval", dest="eval_code", default=None, help="Execute a Python snippet and exit")

    boot = sub.add_parser("bootstrap", help="Bootstrap initial tenant organization and admin account")
    boot.add_argument("--org-slug", required=True)
    boot.add_argument("--org-name", required=True)
    boot.add_argument("--admin-email", required=True)
    boot.add_argument("--admin-name", required=True)
    boot.add_argument("--admin-password", required=True)
    boot.add_argument("--locale", default="ar")

    hash_pw = sub.add_parser(
        "hash-master-password",
        help="Generate an Argon2id hash for `admin_passwd` in aifw.conf / ADMIN_PASSWD env",
    )
    hash_pw.add_argument("--password", default=None, help="Plaintext password (prompts interactively if omitted)")

    sub.add_parser("module-list", help="List discovered modules and their installation state")

    mod_inst = sub.add_parser("module-install", help="Install a module (runs migrations, hooks, and seed data)")
    mod_inst.add_argument("name", help="Module name to install")
    mod_inst.add_argument("--with-demo", action="store_true", help="Also load optional data/demo.json")

    mod_upg = sub.add_parser("module-upgrade", help="Upgrade an installed module (migrations + non-noupdate data)")
    mod_upg.add_argument("name", help="Module name to upgrade")

    mod_uninst = sub.add_parser("module-uninstall", help="Uninstall a module safely (checks dependents & cleans data)")
    mod_uninst.add_argument("name", help="Module name to uninstall")
    mod_uninst.add_argument("--downgrade-schema", action="store_true", help="Also downgrade module Alembic branch to base")

    pf_p = sub.add_parser("pilot-preflight", help="Run AI Sales campaign pre-launch readiness & ROI report")
    pf_p.add_argument("campaign_id", help="Campaign UUID")
    pf_p.add_argument("--org-slug", default="pilot", help="Tenant organization slug")
    return parser


def _cmd_db_list() -> int:
    cfg = get_settings()
    dbs = list_platform_databases(cfg)
    print(f"Active DB: {cfg.active_db_name} (config={cfg.config_file or 'env'})")
    if not dbs:
        print("  (no platform databases found)")
        return 0
    for item in dbs:
        marker = "* " if item["is_active"] else "  "
        print(
            f"{marker}{item['name']:28s}  orgs={item['organizations_count']}  "
            f"users={item['users_count']}  leads={item['leads_count']}"
        )
    return 0


def _cmd_db_create(args: argparse.Namespace) -> int:
    target_name = (args.name or args.database or "").strip()
    if not target_name:
        print("Error: specify a database name via `aifw db-create <name>` or `-d <name>`.")
        return 2
    cfg = get_settings()
    new_cfg = create_platform_database(cfg, db_name=target_name, root_dir=_REPO_ROOT)
    load_demo = True if args.with_demo else (False if args.no_demo else bool(cfg.demo_data))
    if load_demo:
        from scripts.seed_ai_sales_demo import seed as seed_demo

        asyncio.run(seed_demo(cfg=new_cfg, org_slug=args.org_slug))
    else:
        asyncio.run(
            bootstrap_organization_cli(
                org_slug=args.org_slug,
                org_name=args.org_name,
                admin_email=args.admin_email,
                admin_name=args.admin_name,
                admin_password=args.admin_password,
                default_locale=new_cfg.default_locale,
                cfg=new_cfg,
            )
        )
    conf_hint = f"-c {Path(cfg.config_file).name} " if cfg.config_file else ""
    print(f"Created database '{new_cfg.active_db_name}' (demo_data={load_demo}).")
    print(f"Run server on it with: .venv/bin/aifw {conf_hint}-d {new_cfg.active_db_name} server")
    return 0


def _cmd_shell(eval_code: str | None = None) -> int:
    import code

    from framework.ai.rag import HybridRAGService
    from framework.runtime.domain import compile_domain

    cfg = get_settings()
    engine = make_async_engine(cfg=cfg)
    sf = make_session_factory(engine)
    auth = AuthService(sf, cfg=cfg)
    rag = HybridRAGService(sf, cfg=cfg)
    addons = cfg.resolve_addons_paths(_REPO_ROOT)
    manifests = discover_manifests(addons)

    ns: dict[str, Any] = {
        "cfg": cfg,
        "engine": engine,
        "sf": sf,
        "auth": auth,
        "rag": rag,
        "compile_domain": compile_domain,
        "modules": sorted(manifests.keys()),
        "run": asyncio.run,
    }
    try:
        if eval_code:
            exec(compile(eval_code, "<aifw-shell>", "exec"), ns)
            return 0
        banner = (
            f"AI-First Platform v{PLATFORM_VERSION} Developer Shell\n"
            f"DB: {cfg.active_db_name} | Modules: {sorted(manifests.keys())}\n"
            "Preloaded: cfg, engine, sf, auth, rag, compile_domain, modules, run(coro)"
        )
        code.interact(banner=banner, local=ns)
        return 0
    finally:
        asyncio.run(engine.dispose())


def _cmd_db_ops(args: argparse.Namespace) -> int:
    if args.command == "db-upgrade":
        cfg = get_settings()
        alembic_cfg = build_alembic_config(_REPO_ROOT, addons_paths=cfg.resolve_addons_paths(_REPO_ROOT))
        command.upgrade(alembic_cfg, "heads")
        ensure_runtime_role_grants(cfg)
        print(f"Upgraded all Alembic heads on database '{cfg.active_db_name}' successfully.")
        return 0
    if args.command == "db-list":
        return _cmd_db_list()
    if args.command == "db-create":
        return _cmd_db_create(args)
    if args.command == "db-drop":
        target_name = (args.name or args.database or "").strip()
        cfg = get_settings()
        verify_master_password(cfg, args.master_password)
        drop_platform_database(cfg, db_name=target_name)
        print(f"Dropped database '{target_name}' successfully.")
        return 0
    if args.command == "db-backup":
        cfg = get_settings()
        target_name = (args.name or args.database or cfg.active_db_name).strip()
        verify_master_password(cfg, args.master_password)
        out_dir = Path(args.output) if args.output else (_REPO_ROOT / "backups")
        out_path = backup_platform_database(cfg, db_name=target_name, output_dir=out_dir)
        print(f"Backup created successfully: {out_path}")
        return 0
    if args.command == "db-restore":
        cfg = get_settings()
        verify_master_password(cfg, args.master_password)
        restore_platform_database(cfg, db_name=args.name, backup_file=Path(args.file))
        print(f"Restored backup into database '{args.name}' successfully.")
        return 0
    return 1


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    _apply_config_flag(args.config, args.database)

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

    if args.command in {"db-upgrade", "db-list", "db-create", "db-drop", "db-backup", "db-restore"}:
        return _cmd_db_ops(args)

    if args.command == "server":
        import uvicorn

        cfg = get_settings()
        host = args.host or cfg.app_host
        port = args.port or cfg.app_port
        print(
            f"Starting AI-First Platform v{PLATFORM_VERSION} on http://{host}:{port} "
            f"(db={cfg.active_db_name}, config={cfg.config_file or 'env'})"
        )
        uvicorn.run("framework.web.app:create_app", factory=True, host=host, port=port, reload=args.reload)
        return 0

    if args.command == "seed-demo":
        from scripts.seed_ai_sales_demo import seed as seed_demo

        asyncio.run(seed_demo(cfg=get_settings(), org_slug=args.org_slug))
        return 0

    if args.command == "pilot-check":
        report = asyncio.run(run_pilot_check(get_settings()))
        for key, value in report.items():
            print(f"{key}: {value}")
        ok = bool(report["pgvector_installed"] and report["alembic_up_to_date"] and not report["runtime_role_bypassrls"])
        return 0 if ok else 2

    if args.command == "pilot-preflight":
        return _cmd_pilot_preflight(args.campaign_id, org_slug=args.org_slug)

    if args.command == "shell":
        return _cmd_shell(args.eval_code)

    if args.command == "bootstrap":
        res = asyncio.run(
            bootstrap_organization_cli(
                org_slug=args.org_slug,
                org_name=args.org_name,
                admin_email=args.admin_email,
                admin_name=args.admin_name,
                admin_password=args.admin_password,
                default_locale=args.locale,
            )
        )
        print(f"Bootstrapped organization '{res['org_slug']}' (org_id={res['org_id']}, admin={args.admin_email})")
        return 0

    if args.command == "hash-master-password":
        import getpass

        plain = args.password if args.password is not None else getpass.getpass("Master admin_passwd: ")
        hashed = hash_master_password(plain)
        print(hashed)
        return 0

    if args.command in {"module-list", "module-install", "module-upgrade", "module-uninstall"}:
        return _cmd_module_lifecycle(args)

    return 1


def _cmd_pilot_preflight(campaign_id_str: str, *, org_slug: str = "pilot") -> int:
    from uuid import UUID

    from sqlalchemy import select

    from framework.security.models import Organization
    from modules.ai_sales.preflight import get_campaign_roi, run_campaign_preflight

    cfg = get_settings()

    async def _run() -> int:
        engine = make_async_engine(cfg=cfg)
        try:
            sf = make_session_factory(engine)
            auth = AuthService(sf, cfg=cfg)
            async with sf() as session:
                org = (
                    await session.execute(select(Organization).where(Organization.slug == org_slug))
                ).scalar_one_or_none()
            if org is None:
                print(f"Error: organization '{org_slug}' not found.")
                return 2
            cid = UUID(campaign_id_str.strip())
            pf = await run_campaign_preflight(sf, org_id=org.id, campaign_id=cid, auth_service=auth)
            roi = await get_campaign_roi(sf, org_id=org.id, campaign_id=cid)
            print(f"Campaign: {pf['campaign_name']} ({pf['campaign_id']})")
            print(f"Channel: {pf['channel']} | CRM: {pf['crm_provider']} | Dry-Run: {pf['dry_run']}")
            print(f"Preflight Score: {pf['score']}/100 | Ready: {pf['ready_to_launch']}")
            for chk in pf["checks"]:
                print(f"  [{chk['status'].upper():7s}] {chk['label']}: {chk['detail']}")
            print(
                f"ROI: discovered={roi['discovered']} qualified={roi['qualified']} "
                f"sent_live={roi['sent_live']} dry_run={roi['dry_run']} "
                f"reply_rate={roi['reply_rate_pct']}% cost_usd=${roi['estimated_cost_usd']:.4f}"
            )
            return 0 if pf["ready_to_launch"] else 2
        finally:
            await engine.dispose()

    return asyncio.run(_run())


def _cmd_module_lifecycle(args: argparse.Namespace) -> int:
    cfg = get_settings()
    addons = cfg.resolve_addons_paths(_REPO_ROOT)

    async def _run() -> int:
        engine = make_async_engine(cfg=cfg)
        try:
            sf = make_session_factory(engine)
            svc = ModuleLifecycleService(sf)
            if args.command == "module-list":
                rows = await svc.list_modules(addons)
                for m in rows:
                    print(f"{m['name']:24s}  v{m['version']:8s}  state={m['state']:12s}  depends={m['depends']}")
                return 0
            if args.command == "module-install":
                res = await svc.install_module(
                    args.name,
                    root_dir=_REPO_ROOT,
                    addons_paths=addons,
                    cfg=cfg,
                    with_demo=bool(args.with_demo),
                )
                print(f"Installed module '{res['module']}' v{res['version']} (migrated={res['migrated']}).")
                return 0
            if args.command == "module-upgrade":
                res = await svc.upgrade_module(
                    args.name,
                    root_dir=_REPO_ROOT,
                    addons_paths=addons,
                    cfg=cfg,
                )
                print(f"Upgraded module '{res['module']}' v{res['version']} (migrated={res['migrated']}).")
                return 0
            if args.command == "module-uninstall":
                res = await svc.uninstall_module(
                    args.name,
                    root_dir=_REPO_ROOT,
                    addons_paths=addons,
                    cfg=cfg,
                    downgrade_schema=bool(args.downgrade_schema),
                )
                print(
                    f"Uninstalled module '{res['module']}' (downgraded_schema={res['downgraded_schema']})."
                )
                return 0
            return 1
        finally:
            await engine.dispose()

    return asyncio.run(_run())


if __name__ == "__main__":
    raise SystemExit(main())
