from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import Any

from app.agent.llm import LLMResponse
from app.domain.calendar import CalendarError, CalendarEvent, CalendarEventInput


class FakeLLM:
    """Scripted LLM client for agent and worker tests."""

    def __init__(self, responses: list[LLMResponse]) -> None:
        self.responses = list(responses)
        self.calls: list[dict[str, Any]] = []

    async def complete(
        self,
        *,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
    ) -> LLMResponse:
        self.calls.append({"messages": [dict(message) for message in messages], "tools": tools})
        if not self.responses:
            raise AssertionError("FakeLLM has no scripted responses left")
        return self.responses.pop(0)


class FakeCalendar:
    """In-memory calendar gateway for tests."""

    def __init__(
        self,
        events: list[CalendarEvent] | None = None,
        *,
        fail_create: bool = False,
        fail_update: bool = False,
        fail_delete: bool = False,
    ) -> None:
        self.events = list(events or [])
        self.created: list[tuple[str, CalendarEventInput]] = []
        self.updated: list[tuple[str, CalendarEventInput]] = []
        self.deleted: list[str] = []
        self.fail_create = fail_create
        self.fail_update = fail_update
        self.fail_delete = fail_delete

    async def list_events(
        self,
        *,
        calendar_id: str,
        time_min: datetime,
        time_max: datetime,
        timezone: str,
    ) -> list[CalendarEvent]:
        return [
            event
            for event in self.events
            if event.start < time_max.astimezone(UTC) and event.end > time_min.astimezone(UTC)
        ]

    async def create_event(self, *, calendar_id: str, event: CalendarEventInput) -> str:
        if self.fail_create:
            raise CalendarError("fake create failure")
        await asyncio.sleep(0)
        event_id = f"fake-event-{len(self.created) + 1}"
        self.created.append((event_id, event))
        self.events.append(
            CalendarEvent(
                id=event_id,
                summary=event.summary,
                description=event.description,
                start=event.start,
                end=event.end,
                appointment_id=event.appointment_id,
                professional_id=event.professional_id,
                business_slug=event.business_slug,
            )
        )
        return event_id

    async def update_event(
        self,
        *,
        calendar_id: str,
        event_id: str,
        event: CalendarEventInput,
    ) -> None:
        if self.fail_update:
            raise CalendarError("fake update failure")
        self.updated.append((event_id, event))
        self.events = [item for item in self.events if item.id != event_id]
        self.events.append(
            CalendarEvent(
                id=event_id,
                summary=event.summary,
                description=event.description,
                start=event.start,
                end=event.end,
                appointment_id=event.appointment_id,
                professional_id=event.professional_id,
                business_slug=event.business_slug,
            )
        )

    async def delete_event(self, *, calendar_id: str, event_id: str) -> None:
        if self.fail_delete:
            raise CalendarError("fake delete failure")
        self.deleted.append(event_id)
        self.events = [item for item in self.events if item.id != event_id]
