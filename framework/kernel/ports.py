from __future__ import annotations

from enum import StrEnum
from typing import Any, Protocol, TypeVar
from uuid import UUID

from pydantic import BaseModel

TModel = TypeVar("TModel", bound=BaseModel)


class ToolSafetyClass(StrEnum):
    READ_ONLY = "READ_ONLY"
    WRITE = "WRITE"
    WRITE_REQUIRES_APPROVAL = "WRITE_REQUIRES_APPROVAL"
    WRITE_OPTIN_ONLY = "WRITE_OPTIN_ONLY"


class LLMGatewayPort(Protocol):
    async def complete_structured(
        self,
        messages: list[dict[str, str]],
        output_schema: type[TModel],
        *,
        org_id: UUID,
        model_alias: str = "fast",
        max_retries: int = 2,
    ) -> tuple[TModel, dict[str, Any]]: ...


class AgentRuntimePort(Protocol):
    async def start_run(
        self,
        *,
        org_id: UUID,
        user_id: UUID,
        graph_name: str,
        payload: dict[str, Any],
    ) -> dict[str, Any]: ...

    async def resume_run(
        self,
        *,
        org_id: UUID,
        thread_id: str,
        decision: dict[str, Any],
    ) -> dict[str, Any]: ...


class NotificationPort(Protocol):
    async def send(
        self,
        *,
        org_id: UUID,
        channel: str,
        recipient: str,
        subject: str,
        body: str,
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]: ...


class CRMPort(Protocol):
    async def upsert_record(self, *, org_id: UUID, model: str, payload: dict[str, Any]) -> str: ...
