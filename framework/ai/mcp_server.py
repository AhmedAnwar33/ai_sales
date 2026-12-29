from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from uuid import UUID

from mcp.server.mcpserver import MCPServer

from framework.ai.rag import HybridRAGService
from framework.ai.runtime import DurableAgentRuntime
from framework.kernel.ports import ToolSafetyClass


@dataclass(slots=True)
class RegisteredToolMeta:
    name: str
    description: str
    safety_class: ToolSafetyClass


class PlatformMCPServer:
    """
    FastMCP server exposing governed platform tools with explicit ToolSafetyClass enforcement:
    - READ_ONLY tools execute immediately within org/role RLS + ACL boundaries.
    - WRITE_REQUIRES_APPROVAL tools ALWAYS create a durable HITL interrupt() approval run.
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
        self._register_builtin_tools()

    def _register_builtin_tools(self) -> None:
        self._registry["search_knowledge_base"] = RegisteredToolMeta(
            name="search_knowledge_base",
            description="Hybrid pgvector + FTS knowledge search enforcing FORCE RLS and Pre-Retrieval Role ACL.",
            safety_class=ToolSafetyClass.READ_ONLY,
        )
        self._registry["request_sensitive_action"] = RegisteredToolMeta(
            name="request_sensitive_action",
            description="Submit a sensitive write action to the durable LangGraph HITL approval gate.",
            safety_class=ToolSafetyClass.WRITE_REQUIRES_APPROVAL,
        )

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

    def list_tools_metadata(self) -> list[dict[str, str]]:
        return [
            {
                "name": meta.name,
                "description": meta.description,
                "safety_class": meta.safety_class.value,
            }
            for meta in self._registry.values()
        ]
