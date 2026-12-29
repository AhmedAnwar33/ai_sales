from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
from typing import Any
from uuid import UUID, uuid4

from pydantic import BaseModel, Field


class DomainEvent(BaseModel):
    """Typed cross-module domain event (prevents direct module-to-module imports)."""

    event_id: UUID = Field(default_factory=uuid4)
    name: str
    org_id: UUID | None = None
    payload: dict[str, Any] = Field(default_factory=dict)
    occurred_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


EventHandler = Callable[[DomainEvent], Awaitable[None] | None]


class EventBus:
    """In-process async EventBus cleanly replaceable by Transactional Outbox / Redis Streams."""

    def __init__(self) -> None:
        self._subscribers: dict[str, list[EventHandler]] = {}

    def subscribe(self, event_name: str, handler: EventHandler) -> None:
        self._subscribers.setdefault(event_name, []).append(handler)

    async def publish(self, event: DomainEvent) -> int:
        handlers = list(self._subscribers.get(event.name, [])) + list(self._subscribers.get("*", []))
        for handler in handlers:
            result = handler(event)
            if asyncio.iscoroutine(result):
                await result
        return len(handlers)
