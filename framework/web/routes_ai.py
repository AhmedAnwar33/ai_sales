from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field

from framework.ai.mcp_server import PlatformMCPServer
from framework.ai.rag import HybridRAGService
from framework.ai.runtime import DurableAgentRuntime
from framework.kernel.context import OrgContext
from framework.web.auth_deps import require_permission

router = APIRouter(prefix="/api/v1/ai", tags=["AI Engineering Engine"])


class StartRunReq(BaseModel):
    graph_name: str = Field(default="hitl_approval", min_length=2, max_length=120)
    payload: dict[str, Any] = Field(default_factory=dict)


class ResumeRunReq(BaseModel):
    approved: bool
    reason: str = ""
    extra: dict[str, Any] = Field(default_factory=dict)


class IngestDocReq(BaseModel):
    title: str = Field(min_length=2, max_length=255)
    content: str = Field(min_length=1)
    allowed_roles: list[str] = Field(default_factory=list)
    source_uri: str = ""
    metadata: dict[str, Any] = Field(default_factory=dict)


class SearchRagReq(BaseModel):
    query: str = Field(min_length=1, max_length=500)
    limit: int = Field(default=5, ge=1, le=20)


def _get_runtime(request: Request) -> DurableAgentRuntime:
    rt: DurableAgentRuntime = request.app.state.agent_runtime
    return rt


def _get_rag(request: Request) -> HybridRAGService:
    rag: HybridRAGService = request.app.state.rag_service
    return rag


def _get_mcp(request: Request) -> PlatformMCPServer:
    srv: PlatformMCPServer = request.app.state.mcp_server
    return srv


@router.post("/runs", status_code=201)
async def start_agent_run(
    req: StartRunReq,
    ctx: OrgContext = Depends(require_permission("agents", "run")),
    runtime: DurableAgentRuntime = Depends(_get_runtime),
) -> dict[str, Any]:
    return await runtime.start_run(
        org_id=ctx.org_id,
        user_id=ctx.user_id,
        graph_name=req.graph_name,
        payload=req.payload,
    )


@router.get("/runs")
async def list_agent_runs(
    status: str | None = None,
    ctx: OrgContext = Depends(require_permission("agents", "run")),
    runtime: DurableAgentRuntime = Depends(_get_runtime),
) -> dict[str, Any]:
    return {"runs": await runtime.list_runs(org_id=ctx.org_id, status=status)}


@router.get("/runs/{thread_id}")
async def get_agent_run(
    thread_id: str,
    ctx: OrgContext = Depends(require_permission("agents", "run")),
    runtime: DurableAgentRuntime = Depends(_get_runtime),
) -> dict[str, Any]:
    return await runtime.get_run(org_id=ctx.org_id, thread_id=thread_id)


@router.post("/runs/{thread_id}/resume")
async def resume_agent_run(
    thread_id: str,
    req: ResumeRunReq,
    ctx: OrgContext = Depends(require_permission("hitl", "approve")),
    runtime: DurableAgentRuntime = Depends(_get_runtime),
) -> dict[str, Any]:
    decision = {
        "approved": req.approved,
        "reason": req.reason,
        "reviewer_user_id": str(ctx.user_id),
        **req.extra,
    }
    return await runtime.resume_run(org_id=ctx.org_id, thread_id=thread_id, decision=decision)


@router.post("/rag/documents", status_code=201)
async def ingest_rag_document(
    req: IngestDocReq,
    ctx: OrgContext = Depends(require_permission("agents", "run")),
    rag: HybridRAGService = Depends(_get_rag),
) -> dict[str, Any]:
    return await rag.ingest_document(
        org_id=ctx.org_id,
        title=req.title,
        content=req.content,
        allowed_roles=req.allowed_roles,
        source_uri=req.source_uri,
        metadata=req.metadata,
    )


@router.post("/rag/search")
async def search_rag(
    req: SearchRagReq,
    ctx: OrgContext = Depends(require_permission("agents", "run")),
    rag: HybridRAGService = Depends(_get_rag),
) -> dict[str, Any]:
    results = await rag.hybrid_search(
        org_id=ctx.org_id,
        role=ctx.role,
        query=req.query,
        limit=req.limit,
        is_superadmin=ctx.is_superadmin,
    )
    return {"results": results}


@router.get("/mcp/tools")
async def list_mcp_tools(
    _ctx: OrgContext = Depends(require_permission("agents", "run")),
    mcp_srv: PlatformMCPServer = Depends(_get_mcp),
) -> dict[str, Any]:
    return {"tools": mcp_srv.list_tools_metadata()}
