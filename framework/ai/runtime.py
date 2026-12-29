from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any, TypedDict
from uuid import UUID, uuid4

from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt
from psycopg import AsyncConnection
from psycopg.rows import dict_row
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from framework.ai.models import AgentRun
from framework.kernel.errors import AppError
from framework.runtime.config import Settings, get_settings
from framework.runtime.db import tenant_transaction


class ApprovalGraphState(TypedDict, total=False):
    org_id: str
    user_id: str
    action_name: str
    payload: dict[str, Any]
    proposal_summary: str
    approval_decision: dict[str, Any]
    execution_result: dict[str, Any]
    status: str


def _prepare_proposal(state: ApprovalGraphState) -> dict[str, Any]:
    action_name = state.get("action_name", "sensitive_action")
    payload = state.get("payload", {})
    summary = f"Proposed action '{action_name}' with keys={sorted(payload.keys())}"
    return {"proposal_summary": summary, "status": "awaiting_approval"}


def _pure_approval_gate(state: ApprovalGraphState) -> dict[str, Any]:
    """
    PURE HITL interrupt() node (zero external side-effects!).
    LangGraph replays this node on resume, so keeping it pure guarantees zero duplicate side-effects.
    """
    decision = interrupt(
        {
            "action_name": state.get("action_name", "sensitive_action"),
            "proposal_summary": state.get("proposal_summary", ""),
            "payload": state.get("payload", {}),
        }
    )
    decision_dict = decision if isinstance(decision, dict) else {"approved": bool(decision)}
    approved = bool(decision_dict.get("approved", False))
    return {
        "approval_decision": decision_dict,
        "status": "approved" if approved else "rejected",
    }


def _route_after_approval(state: ApprovalGraphState) -> str:
    return "execute_action" if state.get("status") == "approved" else "reject_action"


def _execute_action(state: ApprovalGraphState) -> dict[str, Any]:
    return {
        "status": "completed",
        "execution_result": {
            "executed": True,
            "action_name": state.get("action_name"),
            "payload": state.get("payload", {}),
            "decision": state.get("approval_decision", {}),
        },
    }


def _reject_action(state: ApprovalGraphState) -> dict[str, Any]:
    return {
        "status": "rejected",
        "execution_result": {
            "executed": False,
            "action_name": state.get("action_name"),
            "reason": (state.get("approval_decision") or {}).get("reason", "Rejected by human reviewer"),
        },
    }


def build_approval_graph() -> StateGraph[ApprovalGraphState]:
    builder: StateGraph[ApprovalGraphState] = StateGraph(ApprovalGraphState)
    builder.add_node("prepare_proposal", _prepare_proposal)
    builder.add_node("approval_gate", _pure_approval_gate)
    builder.add_node("execute_action", _execute_action)
    builder.add_node("reject_action", _reject_action)

    builder.add_edge(START, "prepare_proposal")
    builder.add_edge("prepare_proposal", "approval_gate")
    builder.add_conditional_edges(
        "approval_gate",
        _route_after_approval,
        {"execute_action": "execute_action", "reject_action": "reject_action"},
    )
    builder.add_edge("execute_action", END)
    builder.add_edge("reject_action", END)
    return builder


def _to_psycopg_conninfo(sqlalchemy_url: str) -> str:
    """Convert SQLAlchemy postgresql+psycopg:// URL to raw psycopg conninfo."""
    return sqlalchemy_url.replace("postgresql+psycopg://", "postgresql://", 1)


def _serialize_run(row: AgentRun) -> dict[str, Any]:
    return {
        "run_id": str(row.id),
        "org_id": str(row.org_id),
        "user_id": str(row.user_id),
        "thread_id": row.thread_id,
        "graph_name": row.graph_name,
        "status": row.status,
        "input": row.input_json,
        "pending_approval": row.pending_approval_json,
        "output": row.output_json,
        "total_tokens": row.total_tokens,
        "estimated_cost_usd": float(row.estimated_cost_usd),
        "created_at": row.created_at.isoformat(),
    }


class DurableAgentRuntime:
    """
    Restart-resilient LangGraph runtime backed by PostgreSQL AsyncPostgresSaver
    (isolated inside `langgraph_state` schema) + FORCE RLS `agent_runs` ownership checks.
    """

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        *,
        cfg: Settings | None = None,
        checkpoint_db_url: str | None = None,
    ) -> None:
        self._sf = session_factory
        self._cfg = cfg or get_settings()
        self._checkpoint_url = checkpoint_db_url or self._cfg.database_url
        self._setup_done = False

    @asynccontextmanager
    async def _checkpointer(self) -> AsyncIterator[AsyncPostgresSaver]:
        conninfo = _to_psycopg_conninfo(self._checkpoint_url)
        async with await AsyncConnection.connect(
            conninfo,
            options="-c search_path=langgraph_state,public",
            autocommit=True,
            prepare_threshold=0,
            row_factory=dict_row,
        ) as conn:
            saver = AsyncPostgresSaver(conn)
            if not self._setup_done:
                await saver.setup()
                self._setup_done = True
            yield saver

    async def start_run(
        self,
        *,
        org_id: UUID,
        user_id: UUID,
        graph_name: str = "hitl_approval",
        payload: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        run_id = uuid4()
        # Tenant-prefixed thread_id guarantees zero cross-org thread collisions
        thread_id = f"org:{org_id}:{run_id}"
        input_payload = dict(payload or {})
        action_name = str(input_payload.get("action_name") or graph_name)

        async with self._checkpointer() as saver:
            compiled = build_approval_graph().compile(checkpointer=saver)
            config: Any = {"configurable": {"thread_id": thread_id}}
            result = await compiled.ainvoke(
                {
                    "org_id": str(org_id),
                    "user_id": str(user_id),
                    "action_name": action_name,
                    "payload": input_payload,
                },
                config=config,
            )

        interrupts = result.get("__interrupt__") if isinstance(result, dict) else None
        if interrupts:
            first = interrupts[0]
            pending = getattr(first, "value", first)
            status = "awaiting_approval"
            output = None
        else:
            pending = None
            status = str(result.get("status", "completed")) if isinstance(result, dict) else "completed"
            output = result.get("execution_result") if isinstance(result, dict) else None

        async with tenant_transaction(org_id, self._sf) as session:
            rec = AgentRun(
                id=run_id,
                org_id=org_id,
                user_id=user_id,
                thread_id=thread_id,
                graph_name=graph_name,
                status=status,
                input_json=input_payload,
                pending_approval_json=pending if isinstance(pending, dict) else {"value": pending},
                output_json=output,
            )
            session.add(rec)
            await session.flush()
            return _serialize_run(rec)

    async def resume_run(
        self,
        *,
        org_id: UUID,
        thread_id: str,
        decision: dict[str, Any],
    ) -> dict[str, Any]:
        # Step 1: Verify ownership strictly inside FORCE RLS before touching LangGraph checkpointer!
        async with tenant_transaction(org_id, self._sf) as session:
            existing = (
                await session.execute(select(AgentRun).where(AgentRun.thread_id == thread_id))
            ).scalar_one_or_none()
            if existing is None:
                raise AppError("ai.run_not_found", status_code=404, params={"thread_id": thread_id})
            if existing.status != "awaiting_approval":
                raise AppError(
                    "ai.run_not_awaiting_approval",
                    status_code=409,
                    params={"status": existing.status},
                )

        # Step 2: Resume durable PostgreSQL checkpoint (works even after full process restart!)
        async with self._checkpointer() as saver:
            compiled = build_approval_graph().compile(checkpointer=saver)
            config: Any = {"configurable": {"thread_id": thread_id}}
            result = await compiled.ainvoke(Command(resume=decision), config=config)

        final_status = str(result.get("status", "completed")) if isinstance(result, dict) else "completed"
        final_output = result.get("execution_result") if isinstance(result, dict) else None

        async with tenant_transaction(org_id, self._sf) as session:
            rec = (
                await session.execute(select(AgentRun).where(AgentRun.thread_id == thread_id))
            ).scalar_one()
            rec.status = final_status
            rec.pending_approval_json = None
            rec.output_json = final_output
            await session.flush()
            return _serialize_run(rec)

    async def get_run(self, *, org_id: UUID, thread_id: str) -> dict[str, Any]:
        async with tenant_transaction(org_id, self._sf) as session:
            rec = (
                await session.execute(select(AgentRun).where(AgentRun.thread_id == thread_id))
            ).scalar_one_or_none()
            if rec is None:
                raise AppError("ai.run_not_found", status_code=404, params={"thread_id": thread_id})
            return _serialize_run(rec)

    async def list_runs(
        self,
        *,
        org_id: UUID,
        status: str | None = None,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        async with tenant_transaction(org_id, self._sf) as session:
            stmt = select(AgentRun).order_by(AgentRun.created_at.desc()).limit(limit)
            if status:
                stmt = stmt.where(AgentRun.status == status)
            rows = (await session.execute(stmt)).scalars().all()
        return [_serialize_run(r) for r in rows]
