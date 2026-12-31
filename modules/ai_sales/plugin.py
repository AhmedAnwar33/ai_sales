from __future__ import annotations

from typing import Any

from fastapi import Request

from framework.kernel.context import OrgContext
from framework.kernel.hooks import hookimpl
from framework.kernel.menus import MenuItem
from framework.web.routes_web import ViewRecord
from modules.ai_sales.brain_routes import brain_api_router, brain_web_router
from modules.ai_sales.routes import api_router, web_router
from modules.ai_sales.service import AISalesService
from modules.ai_sales.studio_routes import studio_api_router, studio_web_router
from modules.ai_sales.views import (
    build_campaign_form_view,
    build_campaign_list_view,
    build_lead_form_view,
    build_lead_kanban_view,
    build_lead_list_view,
)
from modules.ai_sales.workers import register_ai_sales_worker_handlers


class AISalesLeadsHandler:
    async def load_dict_records(
        self,
        request: Request,
        ctx: OrgContext,
        search_query: str = "",
        mine_only: bool = False,
    ) -> list[dict[str, Any]]:
        svc = AISalesService(
            request.app.state.session_factory,
            event_bus=request.app.state.event_bus,
            chatter=getattr(request.app.state, "chatter_service", None),
            sequences=getattr(request.app.state, "sequence_service", None),
            agent_runtime=getattr(request.app.state, "agent_runtime", None),
        )
        return await svc.list_leads(ctx.org_id, search=search_query, actor=ctx, mine_only=mine_only)

    async def load_records(
        self,
        request: Request,
        ctx: OrgContext,
        search_query: str = "",
    ) -> tuple[list[str], list[ViewRecord]]:
        items = await self.load_dict_records(request, ctx, search_query=search_query)
        records = [
            ViewRecord(
                id=i["id"],
                title=i["company_name"],
                subtitle=i["domain"] or i["sector"],
                meta=f"{i['temperature']} ({i['total_score']}%)",
            )
            for i in items
        ]
        return ["Company", "Domain", "Score"], records


class AISalesCampaignsHandler:
    async def load_dict_records(
        self,
        request: Request,
        ctx: OrgContext,
        search_query: str = "",
        mine_only: bool = False,
    ) -> list[dict[str, Any]]:
        svc = AISalesService(request.app.state.session_factory)
        return await svc.list_campaigns(ctx.org_id)

    async def load_records(
        self,
        request: Request,
        ctx: OrgContext,
        search_query: str = "",
    ) -> tuple[list[str], list[ViewRecord]]:
        items = await self.load_dict_records(request, ctx, search_query=search_query)
        records = [
            ViewRecord(id=i["id"], title=i["name"], subtitle=i["sector"], meta=f"{i['country']} / {i['city']}")
            for i in items
        ]
        return ["Campaign", "Sector", "Market"], records


class AISalesPlugin:
    @hookimpl
    def register_routes(self, app: Any) -> None:
        app.include_router(api_router)
        app.include_router(studio_api_router)
        app.include_router(brain_api_router)
        app.include_router(web_router)
        app.include_router(studio_web_router)
        app.include_router(brain_web_router)
        register_ai_sales_worker_handlers(app)

    @hookimpl
    def register_action_handlers(self, handlers: dict[str, Any]) -> None:
        handlers["ai_sales.leads"] = AISalesLeadsHandler()
        handlers["ai_sales.campaigns"] = AISalesCampaignsHandler()

    @hookimpl
    def register_views(self, registry: Any) -> None:
        registry.register(build_lead_form_view())
        registry.register_list(build_lead_list_view())
        registry.register_kanban(build_lead_kanban_view())
        registry.register(build_campaign_form_view())
        registry.register_list(build_campaign_list_view())

    @hookimpl
    def register_menus(self, registry: Any) -> None:
        registry.register(
            MenuItem(
                id="crm.ai_sales_dashboard",
                label="مقصورة المبيعات الذكية",
                label_en="AI Sales Cockpit",
                icon="ti-gauge",
                url="/app/ai-sales-dashboard",
                parent_id="crm",
                sequence=1,
            )
        )
        registry.register(
            MenuItem(
                id="crm.ai_sales_studio",
                label="الحملات والورك فلو (8 مراحل)",
                label_en="Campaigns & 8-Stage Studio",
                icon="ti-git-branch",
                url="/app/ai-sales-studio",
                parent_id="crm",
                sequence=2,
            )
        )
        registry.register(
            MenuItem(
                id="crm.ai_sales_leads",
                label="العملاء والصفقات 360°",
                label_en="Leads & Deals 360°",
                icon="ti-rocket",
                action_id="ai_sales.leads",
                parent_id="crm",
                sequence=3,
            )
        )
        registry.register(
            MenuItem(
                id="crm.ai_sales_approvals",
                label="مركز الموافقات الموحّد",
                label_en="Approvals Center",
                icon="ti-shield-check",
                url="/app/ai-sales-approvals",
                parent_id="crm",
                sequence=4,
            )
        )
        registry.register(
            MenuItem(
                id="crm.ai_sales_inbox",
                label="صندوق الوارد الذكي",
                label_en="Smart Sales Inbox",
                icon="ti-inbox",
                url="/app/ai-sales-inbox",
                parent_id="crm",
                sequence=5,
            )
        )
        registry.register(
            MenuItem(
                id="crm.ai_sales_settings",
                label="عقل الوكيل والإعدادات",
                label_en="Agent Brain & Settings",
                icon="ti-adjustments",
                url="/app/ai-sales-settings",
                parent_id="crm",
                sequence=6,
            )
        )


def create_plugin() -> AISalesPlugin:
    return AISalesPlugin()
