"""Automatic CRUD REST API (`/api/v1/models/*`) + User-Scoped MCP Invocation (`/api/v1/ai/mcp/invoke`)."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, Field

from framework.ai.mcp_server import PlatformMCPServer
from framework.kernel.context import OrgContext
from framework.kernel.errors import AppError
from framework.runtime.crud import ModelRegistry, RegisteredModelSpec
from framework.runtime.domain import parse_domain_json
from framework.web.auth_deps import get_current_org_context

router = APIRouter(tags=["auto-crud-mcp"])


class RecordPayload(BaseModel):
    values: dict[str, Any] = Field(default_factory=dict)


class OnchangePayload(BaseModel):
    changed_field: str = Field(..., min_length=1, max_length=128)
    values: dict[str, Any] = Field(default_factory=dict)


class MCPInvokePayload(BaseModel):
    tool_name: str = Field(..., min_length=1, max_length=128)
    arguments: dict[str, Any] = Field(default_factory=dict)


def _resolve_model(request: Request, model_name: str) -> RegisteredModelSpec:
    registry: ModelRegistry = request.app.state.model_registry
    spec = registry.get(model_name)
    if spec is None or not spec.expose_api:
        raise AppError("crud.model_not_found", status_code=404, params={"model": model_name})
    return spec


def _assert_perm(ctx: OrgContext, resource: str, action: str) -> None:
    if not ctx.has_permission(resource, action):
        raise AppError("auth.forbidden", status_code=403, params={"permission": f"{resource}:{action}"})


@router.get("/api/v1/models")
async def list_registered_models(
    request: Request,
    ctx: OrgContext = Depends(get_current_org_context),
) -> dict[str, Any]:
    registry: ModelRegistry = request.app.state.model_registry
    items = [
        {
            "model_name": spec.model_name,
            "description": spec.description,
            "permission_resource": spec.permission_resource,
            "can_read": ctx.has_permission(spec.permission_resource, "read"),
            "can_write": ctx.has_permission(spec.permission_resource, "write"),
            "columns": sorted(spec.service.column_names),
            "expose_mcp": spec.expose_mcp,
        }
        for spec in registry.list_specs()
        if spec.expose_api
    ]
    return {"models": items, "count": len(items)}


@router.get("/api/v1/models/{model_name}")
async def auto_crud_search_read(
    model_name: str,
    request: Request,
    domain: str = Query(default="", description="JSON-encoded Odoo-style domain list"),
    order_by: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    include_archived: bool = Query(default=False),
    ctx: OrgContext = Depends(get_current_org_context),
) -> dict[str, Any]:
    spec = _resolve_model(request, model_name)
    _assert_perm(ctx, spec.permission_resource, "read")
    parsed_domain = parse_domain_json(domain)
    items = await spec.service.search_read(
        ctx,
        domain=parsed_domain,
        order_by=order_by,
        limit=limit,
        offset=offset,
        include_archived=include_archived,
    )
    return {"model": spec.model_name, "count": len(items), "items": items}


@router.get("/api/v1/models/{model_name}/name-search")
async def auto_crud_name_search(
    model_name: str,
    request: Request,
    q: str = Query(default=""),
    limit: int = Query(default=10, ge=1, le=50),
    ctx: OrgContext = Depends(get_current_org_context),
) -> dict[str, Any]:
    spec = _resolve_model(request, model_name)
    _assert_perm(ctx, spec.permission_resource, "read")
    items = await spec.service.name_search(ctx, q, limit=limit)
    return {"model": spec.model_name, "items": items}


@router.post("/api/v1/models/{model_name}/onchange")
async def auto_crud_onchange(
    model_name: str,
    payload: OnchangePayload,
    request: Request,
    ctx: OrgContext = Depends(get_current_org_context),
) -> dict[str, Any]:
    """Evaluate `@onchange` handlers + dependent computed fields immediately without DB writes."""
    spec = _resolve_model(request, model_name)
    _assert_perm(ctx, spec.permission_resource, "read")
    return spec.service.evaluate_onchange(
        ctx,
        changed_field=payload.changed_field,
        values=payload.values,
    )


@router.get("/api/v1/models/{model_name}/{record_id}")
async def auto_crud_read(
    model_name: str,
    record_id: UUID,
    request: Request,
    ctx: OrgContext = Depends(get_current_org_context),
) -> dict[str, Any]:
    spec = _resolve_model(request, model_name)
    _assert_perm(ctx, spec.permission_resource, "read")
    return await spec.service.read(ctx, record_id)


@router.post("/api/v1/models/{model_name}", status_code=201)
async def auto_crud_create(
    model_name: str,
    payload: RecordPayload,
    request: Request,
    ctx: OrgContext = Depends(get_current_org_context),
) -> dict[str, Any]:
    spec = _resolve_model(request, model_name)
    _assert_perm(ctx, spec.permission_resource, "write")
    return await spec.service.create(ctx, payload.values)


@router.patch("/api/v1/models/{model_name}/{record_id}")
async def auto_crud_write(
    model_name: str,
    record_id: UUID,
    payload: RecordPayload,
    request: Request,
    ctx: OrgContext = Depends(get_current_org_context),
) -> dict[str, Any]:
    spec = _resolve_model(request, model_name)
    _assert_perm(ctx, spec.permission_resource, "write")
    return await spec.service.write(ctx, record_id, payload.values)


@router.post("/api/v1/models/{model_name}/{record_id}/copy", status_code=201)
async def auto_crud_copy(
    model_name: str,
    record_id: UUID,
    request: Request,
    payload: RecordPayload | None = None,
    ctx: OrgContext = Depends(get_current_org_context),
) -> dict[str, Any]:
    spec = _resolve_model(request, model_name)
    _assert_perm(ctx, spec.permission_resource, "write")
    defaults = payload.values if payload else None
    return await spec.service.copy(ctx, record_id, defaults=defaults)


@router.delete("/api/v1/models/{model_name}/{record_id}")
async def auto_crud_unlink(
    model_name: str,
    record_id: UUID,
    request: Request,
    ctx: OrgContext = Depends(get_current_org_context),
) -> dict[str, Any]:
    spec = _resolve_model(request, model_name)
    _assert_perm(ctx, spec.permission_resource, "write")
    return await spec.service.unlink(ctx, record_id)


@router.post("/api/v1/ai/mcp/invoke")
async def invoke_mcp_tool_as_current_user(
    payload: MCPInvokePayload,
    request: Request,
    ctx: OrgContext = Depends(get_current_org_context),
) -> dict[str, Any]:
    """Execute any registered MCP tool strictly as the authenticated user (zero privilege escalation)."""
    mcp_server: PlatformMCPServer = request.app.state.mcp_server
    return await mcp_server.invoke_tool_as_user(
        payload.tool_name,
        ctx=ctx,
        arguments=payload.arguments,
    )
