from __future__ import annotations

from pathlib import Path

import pytest

from cli.aifw import main as cli_main
from cli.aifw import scaffold_module
from framework.kernel.errors import AppError
from framework.kernel.loader import ModuleLoader, resolve_dependency_order
from framework.kernel.manifest import ActionRegistry, ModuleManifest
from framework.kernel.views import ViewRegistry


@pytest.mark.unit
def test_module_dependency_dag_order_missing_and_cycle() -> None:
    manifests = {
        "ai_sales": ModuleManifest(name="ai_sales", depends=["crm_core"]),
        "crm_core": ModuleManifest(name="crm_core", depends=["base_contacts"]),
        "base_contacts": ModuleManifest(name="base_contacts", depends=[]),
    }
    assert resolve_dependency_order(manifests) == ["base_contacts", "crm_core", "ai_sales"]

    missing = {"ai_sales": ModuleManifest(name="ai_sales", depends=["nonexistent"])}
    with pytest.raises(AppError) as exc_missing:
        resolve_dependency_order(missing)
    assert exc_missing.value.code == "module.missing_dependency"

    cyclic = {
        "mod_a": ModuleManifest(name="mod_a", depends=["mod_b"]),
        "mod_b": ModuleManifest(name="mod_b", depends=["mod_a"]),
    }
    with pytest.raises(AppError) as exc_cycle:
        resolve_dependency_order(cyclic)
    assert exc_cycle.value.code == "module.dependency_cycle"


@pytest.mark.unit
def test_scaffold_cli_creates_rls_module_loadable_by_module_loader(tmp_path: Path) -> None:
    exit_code = cli_main(
        [
            "new-module",
            "inventory_pro",
            "--title-en",
            "Inventory Pro",
            "--title-ar",
            "المخزون",
            "--path",
            "inventory",
            "--modules-dir",
            str(tmp_path),
        ]
    )
    assert exit_code == 0

    mod_dir = tmp_path / "inventory_pro"
    mig_file = mod_dir / "migrations" / "versions" / "inventory_pro_0001_init.py"
    assert (mod_dir / "module.toml").is_file()
    assert (mod_dir / "models.py").is_file()
    assert mig_file.is_file()
    mig_text = mig_file.read_text(encoding="utf-8")
    assert "ENABLE ROW LEVEL SECURITY" in mig_text
    assert "FORCE ROW LEVEL SECURITY" in mig_text
    assert 'branch_labels = ("inventory_pro",)' in mig_text

    # ModuleLoader discovers and registers its action cleanly
    loader = ModuleLoader()
    loaded = loader.load_all(tmp_path)
    assert [m.name for m in loaded] == ["inventory_pro"]
    assert loaded[0].locales_dir is not None
    assert loaded[0].migrations_dir is not None

    reg = ActionRegistry(prefix="/app")
    loader.register_actions(reg)
    action = reg.resolve_path("inventory")
    assert action is not None
    assert action.id == "inventory_pro.items"

    # Declarative Python FormView is scaffolded and auto-registered via plugin hook
    assert (mod_dir / "views.py").is_file()
    view_reg = ViewRegistry()
    loader.register_views(view_reg)
    form_view = view_reg.get("inventory_pro.item_form")
    assert form_view is not None
    assert form_view.statusbar is not None
    assert form_view.statusbar.widget == "statusbar"

    # Disabling skips loading completely
    loader_disabled = ModuleLoader()
    assert loader_disabled.load_all(tmp_path, disabled_modules={"inventory_pro"}) == []

    # Invalid module name rejected
    with pytest.raises(ValueError, match="Invalid module name"):
        scaffold_module("Bad-Name!", modules_dir=tmp_path)
