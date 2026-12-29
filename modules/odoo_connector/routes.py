from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field

from framework.kernel.context import OrgContext
from framework.kernel.errors import AppError
from framework.security.service import AuthService
from framework.web.auth_deps import get_auth_service, require_permission
from modules.odoo_connector.client import OdooConnectionConfig, OdooConnectorClient

api_router = APIRouter(prefix="/api/v1/odoo", tags=["Odoo 19 Connector"])


class SyncLeadReq(BaseModel):
    model: str = Field(default="crm.lead", min_length=3, max_length=80)
    name: str = Field(min_length=2, max_length=200)
    email_from: str = Field(default="", max_length=255)
    partner_name: str = Field(default="", max_length=200)
    description: str = ""


@api_router.post("/sync-lead")
async def sync_lead_to_odoo(
    req: SyncLeadReq,
    request: Request,
    ctx: OrgContext = Depends(require_permission("contacts", "write")),
    auth_service: AuthService = Depends(get_auth_service),
) -> dict[str, Any]:
    """
    Push a lead to the tenant's Odoo instance using credentials stored encrypted
    inside MultiFernet TenantSecret (`namespace='odoo', key='connection'`).
    """
    secret = await auth_service.get_secret(org_id=ctx.org_id, namespace="odoo", secret_key="connection")
    base_url = str(secret.get("base_url") or "").strip()
    database = str(secret.get("database") or "").strip()
    api_key = str(secret.get("api_key") or "").strip()
    if not (base_url and database and api_key):
        raise AppError("odoo.connection_incomplete", status_code=400)

    transport = getattr(request.app.state, "odoo_test_transport", None)
    xmlrpc_exec = getattr(request.app.state, "odoo_test_xmlrpc_executor", None)
    client = OdooConnectorClient(
        OdooConnectionConfig(
            base_url=base_url,
            database=database,
            api_key=api_key,
            username=str(secret.get("username") or ""),
        ),
        transport=transport,
        xmlrpc_executor=xmlrpc_exec,
    )
    data, protocol = await client.call_model(
        req.model,
        "create",
        payload={
            "vals_list": [
                {
                    "name": req.name,
                    "email_from": req.email_from,
                    "partner_name": req.partner_name,
                    "description": req.description,
                }
            ]
        },
    )
    external_id = str(data[0]) if isinstance(data, list) and data else str(data)
    return {"status": "synced", "protocol": protocol, "model": req.model, "external_id": external_id}
