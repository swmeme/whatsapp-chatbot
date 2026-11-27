"""Calendar contracts shared by the domain, the Google client and the tests."""

from __future__ import annotations

from datetime import datetime
from typing import Protocol

from pydantic import BaseModel, ConfigDict, model_validator


class CalendarError(Exception):
    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        retryable: bool = False,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.retryable = retryable


class CalendarNotConfigured(CalendarError):
    pass


class CalendarEvent(BaseModel):
    """An event read from the calendar, including our private markers."""

    model_config = ConfigDict(extra="ignore")

    id: str
    summary: str | None = None
    description: str | None = None
    start: datetime
    end: datetime
    appointment_id: str | None = None
    professional_id: str | None = None
    business_slug: str | None = None


class CalendarEventInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    summary: str
    description: str
    start: datetime
    end: datetime
    timezone: str
    appointment_id: str
    professional_id: str
    business_slug: str

    @model_validator(mode="after")
    def end_must_be_after_start(self) -> CalendarEventInput:
        if self.end <= self.start:
            raise ValueError("end must be after start")
        return self


class CalendarGateway(Protocol):
    async def list_events(
        self,
        *,
        calendar_id: str,
        time_min: datetime,
        time_max: datetime,
        timezone: str,
    ) -> list[CalendarEvent]: ...

    async def create_event(self, *, calendar_id: str, event: CalendarEventInput) -> str: ...

    async def update_event(
        self,
        *,
        calendar_id: str,
        event_id: str,
        event: CalendarEventInput,
    ) -> None: ...

    async def delete_event(self, *, calendar_id: str, event_id: str) -> None: ...
