from __future__ import annotations

from typing import Any

from fastapi import Request

from framework.kernel.context import OrgContext
from framework.kernel.hooks import hookimpl
from framework.kernel.menus import MenuItem
from framework.runtime.crud import BaseCRUDService, RegisteredModelSpec
from framework.runtime.model_logic import ComputedFieldSpec, OnchangeHandlerSpec, OnchangeResult
from framework.security.record_scope import RecordScopePolicy
from framework.web.routes_web import ViewRecord
from modules.contacts_demo.models import Contact
from modules.contacts_demo.routes import api_router, web_router
from modules.contacts_demo.service import ContactsService
from modules.contacts_demo.views import (
    build_contact_form_view,
    build_contact_kanban_view,
    build_contact_list_view,
)


class ContactsActionHandler:
    """Feeds real RLS-isolated contacts into the generic Odoo 18+ /app/contacts views."""

    create_template = "contacts_demo/create_form.html"

    async def load_dict_records(
        self,
        request: Request,
        ctx: OrgContext,
        search_query: str = "",
        mine_only: bool = False,
    ) -> list[dict[str, Any]]:
        svc = ContactsService(
            request.app.state.session_factory,
            event_bus=request.app.state.event_bus,
            chatter=getattr(request.app.state, "chatter_service", None),
            sequences=getattr(request.app.state, "sequence_service", None),
        )
        return await svc.list_contacts(ctx.org_id, search=search_query, actor=ctx, mine_only=mine_only)

    async def load_records(
        self,
        request: Request,
        ctx: OrgContext,
        search_query: str = "",
    ) -> tuple[list[str], list[ViewRecord]]:
        items = await self.load_dict_records(request, ctx, search_query=search_query)
        records = [
            ViewRecord(
                id=item["id"],
                title=item["full_name"],
                subtitle=item["email"],
                meta=f"{item['company'] or '-'} ({item['stage']})",
            )
            for item in items
        ]
        return ["Name", "Email", "Company / Stage"], records


class ContactsDemoPlugin:
    @hookimpl
    def register_routes(self, app: Any) -> None:
        app.include_router(api_router)
        app.include_router(web_router)
        if hasattr(app.state, "model_registry"):
            auth_svc = getattr(app.state, "auth_service", None)

            async def _audit_sudo(session: Any, ctx: OrgContext, action: str, res: str, rid: str, meta: dict[str, Any]) -> None:
                if auth_svc is not None:
                    await auth_svc.record_audit(
                        session,
                        org_id=ctx.org_id,
                        actor_user_id=ctx.user_id,
                        action=action,
                        resource=res,
                        resource_id=rid,
                        metadata=meta,
                    )

            def _compute_email_domain(data: dict[str, Any]) -> str:
                raw_email = str(data.get("email") or "").strip().lower()
                return raw_email.split("@", 1)[1] if "@" in raw_email else ""

            def _onchange_email(data: dict[str, Any], _field: str) -> OnchangeResult:
                raw_email = str(data.get("email") or "").strip().lower()
                if "@" in raw_email and not str(data.get("company") or "").strip():
                    dom = raw_email.split("@", 1)[1].split(".", 1)[0]
                    if dom and dom not in {"gmail", "yahoo", "outlook", "hotmail"}:
                        return OnchangeResult(values={"company": dom.replace("-", " ").title()})
                return OnchangeResult()

            crud = BaseCRUDService(
                app.state.session_factory,
                model_cls=Contact,
                model_name="contacts_demo.contact",
                display_field="full_name",
                tracked_fields=("full_name", "email", "stage", "company"),
                computed_fields=(
                    ComputedFieldSpec(name="email_domain", depends=("email",), compute=_compute_email_domain),
                ),
                onchange_handlers=(OnchangeHandlerSpec(fields=("email",), handler=_onchange_email),),
                event_bus=app.state.event_bus,
                chatter=getattr(app.state, "chatter_service", None),
                scope_filter=lambda stmt, cls, ctx: RecordScopePolicy.apply_owner_scope(stmt, cls.owner_id, ctx),
                audit_fn=_audit_sudo,
            )
            app.state.model_registry.register(
                RegisteredModelSpec(
                    model_name="contacts_demo.contact",
                    service=crud,
                    permission_resource="contacts",
                    description="Demo B2B contacts with owner scope, Chatter & sequences.",
                    expose_api=True,
                    expose_mcp=True,
                    write_requires_hitl=False,
                )
            )

    @hookimpl
    def register_action_handlers(self, handlers: dict[str, Any]) -> None:
        handlers["contacts_demo.contacts"] = ContactsActionHandler()

    @hookimpl
    def register_views(self, registry: Any) -> None:
        registry.register(build_contact_form_view())
        registry.register_list(build_contact_list_view())
        registry.register_kanban(build_contact_kanban_view())

    @hookimpl
    def register_menus(self, registry: Any) -> None:
        registry.register(
            MenuItem(
                id="crm.contacts",
                label="جهات الاتصال",
                label_en="Contacts",
                icon="ti-address-book",
                action_id="contacts_demo.contacts",
                parent_id="crm",
                sequence=1,
            )
        )


def create_plugin() -> ContactsDemoPlugin:
    return ContactsDemoPlugin()
