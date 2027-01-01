from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from mcp.server.mcpserver import MCPServer

from framework.ai.rag import HybridRAGService
from framework.ai.runtime import DurableAgentRuntime
from framework.kernel.context import OrgContext
from framework.kernel.errors import AppError
from framework.kernel.ports import ToolSafetyClass
from framework.runtime.crud import RegisteredModelSpec

UserToolHandler = Callable[[OrgContext, dict[str, Any]], Awaitable[Any]]


@dataclass(slots=True)
class RegisteredToolMeta:
    name: str
    description: str
    safety_class: ToolSafetyClass
    permission: str = ""
    model_name: str = ""


class PlatformMCPServer:
    """
    FastMCP server exposing governed platform tools with explicit ToolSafetyClass enforcement:
    - READ_ONLY tools execute immediately within org/role RLS + ACL boundaries.
    - WRITE_REQUIRES_APPROVAL tools ALWAYS create a durable HITL interrupt() approval run.
    - Every Auto-MCP CRUD tool executes strictly under the caller's `OrgContext` (never escalates privileges).
    """

    def __init__(
        self,
        *,
        rag_service: HybridRAGService,
        agent_runtime: DurableAgentRuntime,
        name: str = "ai-first-platform-mcp",
    ) -> None:
        self.rag_service = rag_service
        self.agent_runtime = agent_runtime
        self.mcp = MCPServer(name)
        self._registry: dict[str, RegisteredToolMeta] = {}
        self._user_handlers: dict[str, UserToolHandler] = {}
        self._register_builtin_tools()

    def _register_builtin_tools(self) -> None:
        self._registry["search_knowledge_base"] = RegisteredToolMeta(
            name="search_knowledge_base",
            description="Hybrid pgvector + FTS knowledge search enforcing FORCE RLS and Pre-Retrieval Role ACL.",
            safety_class=ToolSafetyClass.READ_ONLY,
            permission="rag:read",
        )
        self._registry["request_sensitive_action"] = RegisteredToolMeta(
            name="request_sensitive_action",
            description="Submit a sensitive write action to the durable LangGraph HITL approval gate.",
            safety_class=ToolSafetyClass.WRITE_REQUIRES_APPROVAL,
            permission="agents:run",
        )

        async def _user_search_kb(ctx: OrgContext, args: dict[str, Any]) -> list[dict[str, Any]]:
            return await self.rag_service.hybrid_search(
                org_id=ctx.org_id,
                role=ctx.role,
                query=str(args.get("query") or ""),
                limit=int(args.get("limit") or 5),
                is_superadmin=ctx.is_superadmin,
            )

        async def _user_request_action(ctx: OrgContext, args: dict[str, Any]) -> dict[str, Any]:
            action_name = str(args.get("action_name") or "sensitive_action")
            payload = dict(args.get("payload") or {})
            return await self.agent_runtime.start_run(
                org_id=ctx.org_id,
                user_id=ctx.user_id,
                graph_name="hitl_approval",
                payload={"action_name": action_name, **payload},
            )

        self._user_handlers["search_knowledge_base"] = _user_search_kb
        self._user_handlers["request_sensitive_action"] = _user_request_action

        @self.mcp.tool(name="search_knowledge_base")
        async def _search_kb(org_id: str, role: str, query: str, limit: int = 5) -> list[dict[str, Any]]:
            return await self.rag_service.hybrid_search(
                org_id=UUID(org_id),
                role=role,
                query=query,
                limit=limit,
            )

        @self.mcp.tool(name="request_sensitive_action")
        async def _request_action(
            org_id: str,
            user_id: str,
            action_name: str,
            payload: dict[str, Any],
        ) -> dict[str, Any]:
            return await self.agent_runtime.start_run(
                org_id=UUID(org_id),
                user_id=UUID(user_id),
                graph_name="hitl_approval",
                payload={"action_name": action_name, **payload},
            )

    def register_crud_model(self, spec: RegisteredModelSpec) -> list[str]:
        """Auto-expose permission-checked `search_<model>` and `create_<model>` MCP tools."""
        slug = spec.model_name.strip().lower().replace(".", "_").replace("-", "_")
        search_tool = f"search_{slug}"
        create_tool = f"create_{slug}"
        read_perm = f"{spec.permission_resource}:read"
        write_perm = f"{spec.permission_resource}:write"

        self._registry[search_tool] = RegisteredToolMeta(
            name=search_tool,
            description=f"Search {spec.model_name} records using safe Odoo-style domain filters within user permissions.",
            safety_class=ToolSafetyClass.READ_ONLY,
            permission=read_perm,
            model_name=spec.model_name,
        )
        self._registry[create_tool] = RegisteredToolMeta(
            name=create_tool,
            description=f"Create a {spec.model_name} record (HITL approval gated={spec.write_requires_hitl}) as the caller.",
            safety_class=(
                ToolSafetyClass.WRITE_REQUIRES_APPROVAL if spec.write_requires_hitl else ToolSafetyClass.READ_ONLY
            ),
            permission=write_perm,
            model_name=spec.model_name,
        )

        async def _handle_search(ctx: OrgContext, args: dict[str, Any]) -> dict[str, Any]:
            if not ctx.has_permission(spec.permission_resource, "read"):
                raise AppError("auth.forbidden", status_code=403, params={"permission": read_perm})
            domain = args.get("domain") or []
            limit = int(args.get("limit") or 20)
            items = await spec.service.search_read(ctx, domain=domain, limit=limit)
            return {"model": spec.model_name, "count": len(items), "items": items}

        async def _handle_create(ctx: OrgContext, args: dict[str, Any]) -> dict[str, Any]:
            if not ctx.has_permission(spec.permission_resource, "write"):
                raise AppError("auth.forbidden", status_code=403, params={"permission": write_perm})
            values = dict(args.get("values") or {})
            if spec.write_requires_hitl:
                return await self.agent_runtime.start_run(
                    org_id=ctx.org_id,
                    user_id=ctx.user_id,
                    graph_name="hitl_approval",
                    payload={"action_name": create_tool, "model": spec.model_name, "values": values},
                )
            rec = await spec.service.create(ctx, values)
            return {"model": spec.model_name, "created": rec}

        self._user_handlers[search_tool] = _handle_search
        self._user_handlers[create_tool] = _handle_create

        @self.mcp.tool(name=search_tool)
        async def _mcp_search(org_id: str, user_id: str, role: str, domain: list[Any] | None = None, limit: int = 20) -> dict[str, Any]:
            ctx = OrgContext(
                org_id=UUID(org_id),
                user_id=UUID(user_id),
                role=role,
                permissions=frozenset({read_perm}),
            )
            return await _handle_search(ctx, {"domain": domain or [], "limit": limit})

        @self.mcp.tool(name=create_tool)
        async def _mcp_create(org_id: str, user_id: str, role: str, values: dict[str, Any]) -> dict[str, Any]:
            ctx = OrgContext(
                org_id=UUID(org_id),
                user_id=UUID(user_id),
                role=role,
                permissions=frozenset({write_perm}),
            )
            return await _handle_create(ctx, {"values": values})

        return [search_tool, create_tool]

    async def invoke_tool_as_user(
        self,
        tool_name: str,
        *,
        ctx: OrgContext,
        arguments: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Execute a governed MCP tool strictly under the authenticated user's `OrgContext`."""
        meta = self._registry.get(tool_name)
        handler = self._user_handlers.get(tool_name)
        if meta is None or handler is None:
            raise AppError("mcp.tool_not_found", status_code=404, params={"tool": tool_name})
        if meta.permission and ":" in meta.permission:
            res, act = meta.permission.split(":", 1)
            if not ctx.has_permission(res, act):
                raise AppError("auth.forbidden", status_code=403, params={"permission": meta.permission})
        result = await handler(ctx, dict(arguments or {}))
        return {
            "tool": tool_name,
            "safety_class": meta.safety_class.value,
            "actor_role": ctx.role,
            "result": result,
        }

    def list_tools_metadata(self) -> list[dict[str, str]]:
        return [
            {
                "name": meta.name,
                "description": meta.description,
                "safety_class": meta.safety_class.value,
                "permission": meta.permission,
                "model_name": meta.model_name,
            }
            for meta in self._registry.values()
        ]
