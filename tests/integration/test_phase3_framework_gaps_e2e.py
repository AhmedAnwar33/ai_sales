from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from framework.kernel.context import OrgContext
from framework.kernel.errors import AppError
from framework.runtime.config import get_settings
from framework.runtime.crud import BaseCRUDService
from framework.runtime.db import unscoped_transaction
from framework.runtime.extensions import (
    ExtensionFieldSpec,
    ModelExtension,
    ModelExtensionRecord,
)
from framework.runtime.model_logic import (
    ComputedFieldSpec,
    ConstraintSpec,
    OnchangeHandlerSpec,
    OnchangeResult,
    computed,
    constrains,
    onchange,
)
from framework.runtime.module_data import ExternalDataService, ExternalIdRecord, ExternalRecordSpec
from framework.runtime.module_lifecycle import ModuleLifecycleService
from framework.web.app import create_app
from modules.contacts_demo.models import Contact


async def _bootstrap_org_admin(client: AsyncClient, prefix: str) -> tuple[UUID, UUID, dict[str, str]]:
    tag = uuid4().hex[:6]
    slug = f"{prefix}-{tag}"
    email = f"admin-{tag}@{prefix}.local"
    pw = "Password#2027"
    boot = await client.post(
        "/api/v1/auth/bootstrap",
        json={
            "org_slug": slug,
            "org_name": f"Org {slug}",
            "admin_email": email,
            "admin_name": "Phase3 Admin",
            "admin_password": pw,
        },
    )
    assert boot.status_code == 200, boot.text
    login = await client.post("/api/v1/auth/login", json={"email": email, "password": pw, "org_slug": slug})
    assert login.status_code == 200, login.text
    hdr = {"Authorization": f"Bearer {login.json()['access_token']}"}
    return UUID(boot.json()["org_id"]), UUID(boot.json()["user_id"]), hdr


@pytest.mark.integration
async def test_phase3_computed_inverse_constraints_and_onchange_rest_api(migrated_test_db: str) -> None:
    assert migrated_test_db
    app = create_app(get_settings())
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver") as client:
            org_id, user_id, hdr = await _bootstrap_org_admin(client, "p3-comp")

            # 1) Live onchange endpoint on contacts_demo.contact (zero DB write!)
            oc = await client.post(
                "/api/v1/models/contacts_demo.contact/onchange",
                headers=hdr,
                json={"changed_field": "email", "values": {"email": "cfo@nile-builders.eg", "company": ""}},
            )
            assert oc.status_code == 200, oc.text
            oc_data = oc.json()
            assert oc_data["values"]["company"] == "Nile Builders"
            assert oc_data["values"]["email_domain"] == "nile-builders.eg"

            # 2) Auto-CRUD create/read returns computed `email_domain`
            created = await client.post(
                "/api/v1/models/contacts_demo.contact",
                headers=hdr,
                json={"values": {"full_name": "Nadia Hassan", "email": "nadia@cairo-erp.eg", "company": "Cairo ERP"}},
            )
            assert created.status_code == 201
            assert created.json()["email_domain"] == "cairo-erp.eg"

        # 3) Custom BaseCRUDService subclass with decorated @computed (store=True + inverse), @onchange, @constrains
        class _SmartContactService(BaseCRUDService[Contact]):
            model_cls = Contact
            model_name = "contacts_demo.smart_contact"
            display_field = "full_name"

            @computed(
                "notes",
                depends=("company", "stage"),
                store=True,
                inverse=lambda _cur, val: {"company": str(val).replace("AUTO:", "").strip()},
            )
            def _compute_notes(self, data: dict[str, Any]) -> str:
                return f"AUTO:{data.get('company') or 'N/A'} [{data.get('stage') or 'lead'}]"

            @onchange("stage")
            def _on_stage(self, data: dict[str, Any], _field: str) -> OnchangeResult:
                if data.get("stage") == "customer":
                    return OnchangeResult(warning={"title": "Customer", "message": "Converted to paying customer"})
                return OnchangeResult()

            @constrains("full_name")
            def _check_name(self, data: dict[str, Any]) -> None:
                if len(str(data.get("full_name") or "").strip()) < 3:
                    raise ValueError("full_name must be at least 3 chars")

        svc = _SmartContactService(app.state.session_factory)
        ctx = OrgContext(user_id=user_id, org_id=org_id, role="tenant_admin")

        # Constraint blocks invalid short name
        with pytest.raises(AppError) as exc_short:
            await svc.create(ctx, {"full_name": "Al", "email": "al@test.eg"})
        assert exc_short.value.code == "validation.constraint_failed"

        # Stored computed field persists automatically on create & recomputes on write
        rec = await svc.create(ctx, {"full_name": "Kareem Adel", "email": "k@test.eg", "company": "Delta", "stage": "lead"})
        assert rec["notes"] == "AUTO:Delta [lead]"

        updated = await svc.write(ctx, UUID(rec["id"]), {"stage": "qualified"})
        assert updated["notes"] == "AUTO:Delta [qualified]"

        # Inverse write translates `notes` -> `company` and recomputes `notes`
        inv = await svc.write(ctx, UUID(rec["id"]), {"notes": "AUTO:Nile Corp"})
        assert inv["company"] == "Nile Corp"
        assert inv["notes"] == "AUTO:Nile Corp [qualified]"

        oc_smart = svc.evaluate_onchange(ctx, changed_field="stage", values={"stage": "customer", "company": "Nile"})
        assert oc_smart["warning"] is not None
        assert oc_smart["computed"]["notes"] == "AUTO:Nile [customer]"
    finally:
        await app.state.engine.dispose()
        await app.state.admin_engine.dispose()


@pytest.mark.integration
async def test_phase3_cross_module_model_extension_with_force_rls_and_hooks(migrated_test_db: str) -> None:
    assert migrated_test_db
    app = create_app(get_settings())
    hook_events: list[str] = []

    async def _ext_before_create(_ctx: OrgContext, vals: dict[str, Any]) -> dict[str, Any]:
        hook_events.append("before_create")
        return vals

    async def _ext_after_create(_ctx: OrgContext, rec: dict[str, Any]) -> None:
        hook_events.append(f"after_create:{rec['id']}")

    # Module B ("loyalty_addon") extends Module A's ("contacts_demo.contact") model without touching Module A!
    app.state.model_extension_registry.register(
        ModelExtension(
            target_model="contacts_demo.contact",
            module_name="loyalty_addon",
            extra_fields=(
                ExtensionFieldSpec("loyalty_tier", default="bronze"),
                ExtensionFieldSpec("loyalty_points", field_type="integer", default=0),
            ),
            computed_fields=(
                ComputedFieldSpec(
                    name="vip_badge",
                    depends=("loyalty_tier", "loyalty_points"),
                    compute=lambda d: f"{str(d.get('loyalty_tier') or 'bronze').upper()}:{int(d.get('loyalty_points') or 0)}",
                ),
            ),
            onchange_handlers=(
                OnchangeHandlerSpec(
                    fields=("loyalty_points",),
                    handler=lambda d, _f: {"loyalty_tier": "gold" if int(d.get("loyalty_points") or 0) >= 100 else "bronze"},
                ),
            ),
            constraints=(
                ConstraintSpec(
                    fields=("loyalty_points",),
                    name="non_negative_points",
                    validator=lambda d: (_ for _ in ()).throw(ValueError("points must be >= 0"))
                    if int(d.get("loyalty_points") or 0) < 0
                    else None,
                ),
            ),
            before_create=_ext_before_create,
            after_create=_ext_after_create,
        )
    )

    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver") as client:
            _org_a, _uid_a, hdr_a = await _bootstrap_org_admin(client, "p3-ext-a")
            _org_b, _uid_b, hdr_b = await _bootstrap_org_admin(client, "p3-ext-b")

            # Extension constraint rejects negative points
            bad = await client.post(
                "/api/v1/models/contacts_demo.contact",
                headers=hdr_a,
                json={"values": {"full_name": "Bad Points", "email": "bp@ext.eg", "loyalty_points": -5}},
            )
            assert bad.status_code == 422

            # Extension onchange cascades into extension computed field
            oc = await client.post(
                "/api/v1/models/contacts_demo.contact/onchange",
                headers=hdr_a,
                json={"changed_field": "loyalty_points", "values": {"loyalty_points": 250}},
            )
            assert oc.status_code == 200
            assert oc.json()["values"]["loyalty_tier"] == "gold"
            assert oc.json()["values"]["vip_badge"] == "GOLD:250"

            # Create with extension fields -> hooks fire + persisted cleanly
            created = await client.post(
                "/api/v1/models/contacts_demo.contact",
                headers=hdr_a,
                json={
                    "values": {
                        "full_name": "VIP Partner",
                        "email": "vip@partner.eg",
                        "loyalty_tier": "gold",
                        "loyalty_points": 150,
                    }
                },
            )
            assert created.status_code == 201, created.text
            cid = created.json()["id"]
            assert created.json()["loyalty_tier"] == "gold"
            assert created.json()["vip_badge"] == "GOLD:150"
            assert "before_create" in hook_events
            assert f"after_create:{cid}" in hook_events

            # Read & copy preserve extension fields
            got = await client.get(f"/api/v1/models/contacts_demo.contact/{cid}", headers=hdr_a)
            assert got.status_code == 200 and got.json()["loyalty_points"] == 150

            copied = await client.post(f"/api/v1/models/contacts_demo.contact/{cid}/copy", headers=hdr_a)
            assert copied.status_code == 201 and copied.json()["loyalty_tier"] == "gold"

            # FORCE RLS proof: Org B cannot read Org A's record & unscoped DB sees 0 core_model_extensions rows!
            assert (await client.get(f"/api/v1/models/contacts_demo.contact/{cid}", headers=hdr_b)).status_code == 404
            async with unscoped_transaction(app.state.session_factory) as session:
                assert (await session.execute(select(ModelExtensionRecord))).scalars().all() == []

            # Unlink deletes extension rows cleanly
            assert (await client.delete(f"/api/v1/models/contacts_demo.contact/{cid}", headers=hdr_a)).status_code == 200
    finally:
        await app.state.engine.dispose()
        await app.state.admin_engine.dispose()


@pytest.mark.integration
async def test_phase3_external_ids_noupdate_demo_ref_rls_and_purge(migrated_test_db: str) -> None:
    assert migrated_test_db
    app = create_app(get_settings())
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver") as client:
            org_a, uid_a, _hdr_a = await _bootstrap_org_admin(client, "p3-data-a")
            org_b, uid_b, _hdr_b = await _bootstrap_org_admin(client, "p3-data-b")

        ctx_a = OrgContext(user_id=uid_a, org_id=org_a, role="tenant_admin", permissions=frozenset({"contacts:read", "contacts:write"}))
        ctx_b = OrgContext(user_id=uid_b, org_id=org_b, role="tenant_admin", permissions=frozenset({"contacts:read", "contacts:write"}))
        ext_svc: ExternalDataService = app.state.external_data_service
        reg = app.state.model_registry

        seed_records = [
            ExternalRecordSpec(
                xml_id="contact_core",
                model_name="contacts_demo.contact",
                values={"full_name": "Core Contact v1", "email": "core@seed.eg", "stage": "lead"},
                noupdate=False,
                is_demo=False,
            ),
            ExternalRecordSpec(
                xml_id="contact_locked",
                model_name="contacts_demo.contact",
                values={"full_name": "User Editable v1", "email": "locked@seed.eg", "stage": "lead"},
                noupdate=True,
                is_demo=False,
            ),
            ExternalRecordSpec(
                xml_id="contact_demo_only",
                model_name="contacts_demo.contact",
                values={"full_name": "Demo Prospect", "email": "demo@seed.eg", "stage": "lead"},
                noupdate=False,
                is_demo=True,
            ),
        ]

        # 1) Initial load without demo -> skips demo record
        s1 = await ext_svc.load_records(ctx_a, module="seed_pack", records=seed_records, model_registry=reg, include_demo=False)
        assert s1 == {"created": 2, "updated": 0, "skipped_noupdate": 0, "skipped_demo": 1}

        core_ref = await ext_svc.ref(ctx_a, "seed_pack.contact_core")
        locked_ref = await ext_svc.ref(ctx_a, "seed_pack.contact_locked")
        assert await ext_svc.resolve_id(ctx_a, "seed_pack.contact_demo_only") is None

        # User customizes the noupdate=True record
        contact_svc = reg.get("contacts_demo.contact")
        assert contact_svc is not None
        await contact_svc.service.write(ctx_a, UUID(locked_ref["record_id"]), {"full_name": "Customized By Tenant"})

        # 2) Re-load upgraded data with include_demo=True:
        #    - contact_core (noupdate=False) IS updated
        #    - contact_locked (noupdate=True) IS preserved!
        #    - contact_demo_only IS created
        upgraded_records = [
            ExternalRecordSpec(
                xml_id="contact_core",
                model_name="contacts_demo.contact",
                values={"full_name": "Core Contact v2", "email": "core@seed.eg", "stage": "qualified"},
                noupdate=False,
            ),
            ExternalRecordSpec(
                xml_id="contact_locked",
                model_name="contacts_demo.contact",
                values={"full_name": "Should Not Overwrite", "email": "locked@seed.eg", "stage": "qualified"},
                noupdate=True,
            ),
            seed_records[2],
        ]
        s2 = await ext_svc.load_records(ctx_a, module="seed_pack", records=upgraded_records, model_registry=reg, include_demo=True)
        assert s2 == {"created": 1, "updated": 1, "skipped_noupdate": 1, "skipped_demo": 0}

        assert (await contact_svc.service.read(ctx_a, UUID(core_ref["record_id"])))["full_name"] == "Core Contact v2"
        assert (await contact_svc.service.read(ctx_a, UUID(locked_ref["record_id"])))["full_name"] == "Customized By Tenant"

        # 3) FORCE RLS isolation: Org B & unscoped transaction see ZERO of Org A's external IDs
        assert await ext_svc.resolve_id(ctx_b, "seed_pack.contact_core") is None
        async with unscoped_transaction(app.state.session_factory) as session:
            assert (await session.execute(select(ExternalIdRecord))).scalars().all() == []

        # 4) Purge deletes all 3 records & external IDs cleanly
        purged = await ext_svc.purge_module_data(ctx_a, module="seed_pack", model_registry=reg)
        assert purged == {"unlinked_records": 3, "removed_external_ids": 3}
        assert await ext_svc.list_module_ids(ctx_a, "seed_pack") == []
    finally:
        await app.state.engine.dispose()
        await app.state.admin_engine.dispose()


@pytest.mark.integration
async def test_phase3_module_lifecycle_install_upgrade_uninstall_and_dependency_guard(
    migrated_test_db: str,
    tmp_path: Path,
) -> None:
    assert migrated_test_db
    app = create_app(get_settings())
    cfg = get_settings()

    # Create two isolated test modules in tmp_path: `base_pack` and `child_pack` (depends on `base_pack`)
    base_dir = tmp_path / "base_pack"
    child_dir = tmp_path / "child_pack"
    (base_dir / "data").mkdir(parents=True)
    (child_dir / "data").mkdir(parents=True)

    (base_dir / "module.toml").write_text(
        'name = "base_pack"\nversion = "1.0.0"\ndepends = []\npermissions = []\nenabled_by_default = false\n',
        encoding="utf-8",
    )
    (child_dir / "module.toml").write_text(
        'name = "child_pack"\nversion = "1.0.0"\ndepends = ["base_pack"]\npermissions = []\nenabled_by_default = false\n',
        encoding="utf-8",
    )
    (child_dir / "data" / "seed.json").write_text(
        json.dumps(
            [
                {
                    "xml_id": "welcome_contact",
                    "model": "contacts_demo.contact",
                    "values": {"full_name": "Child Pack Seed Contact", "email": "seed@childpack.eg"},
                    "noupdate": False,
                }
            ]
        ),
        encoding="utf-8",
    )

    hook_trace: list[str] = []

    class _FakePlugin:
        def pre_install(self) -> None:
            hook_trace.append("pre_install")

        def post_install(self) -> None:
            hook_trace.append("post_install")

        def pre_migrate(self) -> None:
            hook_trace.append("pre_migrate")

        def post_migrate(self) -> None:
            hook_trace.append("post_migrate")

        def pre_uninstall(self) -> None:
            hook_trace.append("pre_uninstall")

    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver") as client:
            org_id, uid, hdr = await _bootstrap_org_admin(client, "p3-mod")

            # Verify live REST API /api/v1/modules lists built-in modules
            mods_res = await client.get("/api/v1/modules", headers=hdr)
            assert mods_res.status_code == 200
            names = {m["name"] for m in mods_res.json()["modules"]}
            assert {"ai_sales", "contacts_demo"} <= names

        ctx = OrgContext(
            user_id=uid,
            org_id=org_id,
            role="tenant_admin",
            permissions=frozenset({"contacts:read", "contacts:write"}),
        )
        lifecycle: ModuleLifecycleService = app.state.module_lifecycle
        plugin = _FakePlugin()

        # 1) Installing `child_pack` automatically installs dependency `base_pack` + loads data/seed.json
        inst = await lifecycle.install_module(
            "child_pack",
            root_dir=tmp_path,
            addons_paths=[tmp_path],
            cfg=cfg,
            model_registry=app.state.model_registry,
            ctx=ctx,
            run_migrations=False,
            plugin=plugin,
        )
        assert inst["state"] == "installed"
        assert inst["data"]["created"] == 1
        assert hook_trace[:2] == ["pre_install", "post_install"]
        assert await app.state.external_data_service.resolve_id(ctx, "child_pack.welcome_contact") is not None

        # 2) Dependency safety guard: uninstalling `base_pack` MUST fail with 409 while `child_pack` is installed!
        with pytest.raises(AppError) as exc_dep:
            await lifecycle.uninstall_module(
                "base_pack",
                root_dir=tmp_path,
                addons_paths=[tmp_path],
                cfg=cfg,
                ctx=ctx,
                downgrade_schema=False,
            )
        assert exc_dep.value.status_code == 409
        assert exc_dep.value.code == "module.has_installed_dependents"

        # 3) Upgrade `child_pack` runs pre_migrate/post_migrate and refreshes seed data idempotently
        upg = await lifecycle.upgrade_module(
            "child_pack",
            root_dir=tmp_path,
            addons_paths=[tmp_path],
            cfg=cfg,
            model_registry=app.state.model_registry,
            ctx=ctx,
            run_migrations=False,
            plugin=plugin,
        )
        assert upg["upgraded"] is True and upg["data"]["updated"] == 1
        assert "pre_migrate" in hook_trace and "post_migrate" in hook_trace

        # 4) Uninstall `child_pack` -> purges seed data & marks uninstalled, then `base_pack` uninstalls cleanly!
        uninst_child = await lifecycle.uninstall_module(
            "child_pack",
            root_dir=tmp_path,
            addons_paths=[tmp_path],
            cfg=cfg,
            model_registry=app.state.model_registry,
            extension_registry=app.state.model_extension_registry,
            ctx=ctx,
            purge_data=True,
            downgrade_schema=False,
            plugin=plugin,
        )
        assert uninst_child["state"] == "uninstalled"
        assert uninst_child["purge"]["unlinked_records"] == 1
        assert "pre_uninstall" in hook_trace
        assert await app.state.external_data_service.resolve_id(ctx, "child_pack.welcome_contact") is None

        uninst_base = await lifecycle.uninstall_module(
            "base_pack",
            root_dir=tmp_path,
            addons_paths=[tmp_path],
            cfg=cfg,
            ctx=ctx,
            downgrade_schema=False,
        )
        assert uninst_base["state"] == "uninstalled"
    finally:
        await app.state.engine.dispose()
        await app.state.admin_engine.dispose()
