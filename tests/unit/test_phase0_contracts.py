from __future__ import annotations

from uuid import uuid4

import pytest
from cryptography.fernet import Fernet

from framework.kernel.errors import AppError
from framework.kernel.events import DomainEvent, EventBus
from framework.kernel.manifest import ActionDefinition, ActionRegistry
from framework.kernel.registry import ProviderRegistry
from framework.runtime.config import Settings, validate_runtime_security


@pytest.mark.unit
def test_action_registry_odoo18_clean_urls_and_fallback() -> None:
    reg = ActionRegistry(prefix="/app")
    contacts = ActionDefinition(
        id="contacts",
        module="crm",
        path="contacts",
        model="contact",
        title_key="crm.contacts.title",
        views=["list", "kanban", "form"],
    )
    unnamed = ActionDefinition(
        id="lead_pipeline",
        module="crm",
        model="lead",
        title_key="crm.leads.title",
    )

    assert reg.register(contacts) == "/app/contacts"
    assert reg.register(unnamed) == "/app/action-lead-pipeline"
    assert reg.resolve_path("contacts") is contacts
    assert reg.resolve_path("action-lead-pipeline") is unnamed
    assert reg.url_for("contacts", query={"view": "kanban", "page": 2}) == "/app/contacts?view=kanban&page=2"
    assert reg.url_for("contacts", record_id=46) == "/app/contacts/46"
    assert reg.url_for("contacts", create=True) == "/app/contacts/new"

    # Duplicate path must fail fast at boot time
    dup = ActionDefinition(id="contacts_v2", module="sales", path="contacts", model="x", title_key="x")
    with pytest.raises(AppError) as exc_info:
        reg.register(dup)
    assert exc_info.value.code == "routing.duplicate_action_path"


@pytest.mark.unit
def test_reserved_action_paths_are_rejected() -> None:
    for bad in ("new", "static", "auth", "admin", "api", "INVALID_SLUG"):
        with pytest.raises(ValueError):
            ActionDefinition(id="x", module="m", path=bad, model="m", title_key="t")


@pytest.mark.unit
def test_provider_registry_and_event_bus() -> None:
    providers = ProviderRegistry()

    @providers.register("llm", "dummy")
    def _make_dummy(model: str = "fast") -> dict[str, str]:
        return {"model": model}

    assert providers.resolve("llm", "dummy", {"model": "pro"}) == {"model": "pro"}
    assert providers.list_providers() == {"llm": ["dummy"]}

    with pytest.raises(AppError) as exc_info:
        providers.resolve("llm", "missing")
    assert exc_info.value.code == "registry.provider_not_found"


@pytest.mark.unit
async def test_event_bus_publishes_to_named_and_wildcard_handlers() -> None:
    bus = EventBus()
    received: list[str] = []

    async def on_created(ev: DomainEvent) -> None:
        received.append(f"named:{ev.name}")

    def on_any(ev: DomainEvent) -> None:
        received.append(f"any:{ev.name}")

    bus.subscribe("contact.created", on_created)
    bus.subscribe("*", on_any)

    count = await bus.publish(DomainEvent(name="contact.created", org_id=uuid4(), payload={"id": 46}))
    assert count == 2
    assert received == ["named:contact.created", "any:contact.created"]


@pytest.mark.unit
def test_validate_runtime_security_fails_fast_in_production() -> None:
    # Development permits defaults
    validate_runtime_security(Settings(app_env="development", _env_file=None))

    # Production with weak JWT secret -> RuntimeError
    with pytest.raises(RuntimeError, match="JWT_SECRET"):
        validate_runtime_security(Settings(app_env="production", _env_file=None))

    # Production with strong JWT but missing FERNET_MASTER_KEY -> RuntimeError
    strong_jwt = "x" * 40
    with pytest.raises(RuntimeError, match="FERNET_MASTER_KEY"):
        validate_runtime_security(
            Settings(app_env="production", jwt_secret=strong_jwt, fernet_master_key="", _env_file=None)
        )

    # Production with valid MultiFernet keys + non-placeholder DB URLs -> passes cleanly
    k1 = Fernet.generate_key().decode("utf-8")
    k2 = Fernet.generate_key().decode("utf-8")
    prod_db = "postgresql+psycopg://app_user:real_secret_pw@pg:5432/prod_db"
    validate_runtime_security(
        Settings(
            app_env="production",
            auth_enforce_jwt=True,
            jwt_secret=strong_jwt,
            fernet_master_key=f"{k1},{k2}",
            database_url=prod_db,
            database_owner_url=prod_db,
            database_admin_url=prod_db,
            _env_file=None,
        )
    )
