from __future__ import annotations

from typing import Any

from fastapi import Request

from framework.kernel.context import OrgContext
from framework.kernel.hooks import hookimpl
from framework.web.routes_web import ViewRecord
from modules.contacts_demo.routes import api_router, web_router
from modules.contacts_demo.service import ContactsService
from modules.contacts_demo.views import build_contact_form_view


class ContactsActionHandler:
    """Feeds real RLS-isolated contacts into the generic Odoo 18+ /app/contacts views."""

    create_template = "contacts_demo/create_form.html"

    async def load_records(
        self,
        request: Request,
        ctx: OrgContext,
        search_query: str = "",
    ) -> tuple[list[str], list[ViewRecord]]:
        svc = ContactsService(request.app.state.session_factory, event_bus=request.app.state.event_bus)
        items = await svc.list_contacts(ctx.org_id, search=search_query)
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

    @hookimpl
    def register_action_handlers(self, handlers: dict[str, Any]) -> None:
        handlers["contacts_demo.contacts"] = ContactsActionHandler()

    @hookimpl
    def register_views(self, registry: Any) -> None:
        registry.register(build_contact_form_view())


def create_plugin() -> ContactsDemoPlugin:
    return ContactsDemoPlugin()
