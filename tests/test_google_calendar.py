from __future__ import annotations

import json
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

import httpx
import pytest
import respx

from app.core.config import Settings
from app.domain.calendar import CalendarError, CalendarEventInput
from app.services.google_calendar import GoogleCalendarClient, build_google_calendar

CALENDAR_ID = "agenda@group.calendar.google.com"
BASE_URL = "https://www.googleapis.com/calendar/v3"
EVENTS_URL = f"{BASE_URL}/calendars/agenda%40group.calendar.google.com/events"
TZ = ZoneInfo("America/Sao_Paulo")


async def _token() -> str:
    return "test-token"


def test_build_calendar_without_credentials_returns_none() -> None:
    settings = Settings(
        _env_file=None,
        google_service_account_json=None,
        google_service_account_file=None,
    )

    assert build_google_calendar(settings) is None


@respx.mock
async def test_list_events_parses_markers_and_all_day() -> None:
    route = respx.get(EVENTS_URL).mock(
        return_value=httpx.Response(
            200,
            json={
                "items": [
                    {
                        "id": "evt-1",
                        "summary": "Corte - Ana",
                        "start": {"dateTime": "2026-12-01T09:00:00-03:00"},
                        "end": {"dateTime": "2026-12-01T09:30:00-03:00"},
                        "extendedProperties": {
                            "private": {
                                "appointment_id": "appt-1",
                                "professional_id": "joao",
                                "business_slug": "barbearia-do-joao",
                            }
                        },
                    },
                    {
                        "id": "evt-2",
                        "summary": "Feriado",
                        "start": {"date": "2026-12-02"},
                        "end": {"date": "2026-12-03"},
                    },
                    {
                        "id": "evt-3",
                        "status": "cancelled",
                        "start": {"dateTime": "2026-12-01T15:00:00-03:00"},
                        "end": {"dateTime": "2026-12-01T16:00:00-03:00"},
                    },
                ]
            },
        )
    )
    client = GoogleCalendarClient(token_provider=_token)

    try:
        events = await client.list_events(
            calendar_id=CALENDAR_ID,
            time_min=datetime(2026, 12, 1, 0, 0, tzinfo=TZ),
            time_max=datetime(2026, 12, 3, 0, 0, tzinfo=TZ),
            timezone="America/Sao_Paulo",
        )
    finally:
        await client.close()

    assert len(events) == 2
    assert events[0].appointment_id == "appt-1"
    assert events[0].professional_id == "joao"
    assert events[0].start == datetime(2026, 12, 1, 9, 0, tzinfo=TZ)
    assert events[1].start == datetime(2026, 12, 2, 0, 0, tzinfo=TZ)
    assert events[1].end == datetime(2026, 12, 3, 0, 0, tzinfo=TZ)

    request = route.calls[0].request
    assert request.headers["authorization"] == "Bearer test-token"
    assert request.url.params["singleEvents"] == "true"


@respx.mock
async def test_list_events_follows_pagination() -> None:
    respx.get(EVENTS_URL).mock(
        side_effect=[
            httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "id": "evt-1",
                            "start": {"dateTime": "2026-12-01T09:00:00-03:00"},
                            "end": {"dateTime": "2026-12-01T09:30:00-03:00"},
                        }
                    ],
                    "nextPageToken": "next-page",
                },
            ),
            httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "id": "evt-2",
                            "start": {"dateTime": "2026-12-01T10:00:00-03:00"},
                            "end": {"dateTime": "2026-12-01T10:30:00-03:00"},
                        }
                    ]
                },
            ),
        ]
    )
    client = GoogleCalendarClient(token_provider=_token)

    try:
        events = await client.list_events(
            calendar_id=CALENDAR_ID,
            time_min=datetime(2026, 12, 1, 0, 0, tzinfo=TZ),
            time_max=datetime(2026, 12, 2, 0, 0, tzinfo=TZ),
            timezone="America/Sao_Paulo",
        )
    finally:
        await client.close()

    assert [event.id for event in events] == ["evt-1", "evt-2"]


@respx.mock
async def test_create_event_sends_private_markers() -> None:
    route = respx.post(EVENTS_URL).mock(return_value=httpx.Response(200, json={"id": "evt-new"}))
    event = CalendarEventInput(
        summary="Corte - Ana",
        description="Serviço: Corte",
        start=datetime(2026, 12, 1, 12, 0, tzinfo=UTC),
        end=datetime(2026, 12, 1, 12, 30, tzinfo=UTC),
        timezone="America/Sao_Paulo",
        appointment_id="appt-1",
        professional_id="joao",
        business_slug="barbearia-do-joao",
    )
    client = GoogleCalendarClient(token_provider=_token)

    try:
        event_id = await client.create_event(calendar_id=CALENDAR_ID, event=event)
    finally:
        await client.close()

    assert event_id == "evt-new"
    body = json.loads(route.calls[0].request.content)
    assert body["start"]["timeZone"] == "America/Sao_Paulo"
    assert body["start"]["dateTime"] == "2026-12-01T09:00:00-03:00"
    assert body["extendedProperties"]["private"] == {
        "appointment_id": "appt-1",
        "professional_id": "joao",
        "business_slug": "barbearia-do-joao",
    }


@respx.mock
async def test_update_event_uses_patch() -> None:
    route = respx.patch(f"{EVENTS_URL}/evt-1").mock(return_value=httpx.Response(200, json={}))
    event = CalendarEventInput(
        summary="Corte - Ana",
        description="Remarcado",
        start=datetime(2026, 12, 1, 12, 0, tzinfo=UTC),
        end=datetime(2026, 12, 1, 12, 30, tzinfo=UTC),
        timezone="America/Sao_Paulo",
        appointment_id="appt-1",
        professional_id="joao",
        business_slug="barbearia-do-joao",
    )
    client = GoogleCalendarClient(token_provider=_token)

    try:
        await client.update_event(calendar_id=CALENDAR_ID, event_id="evt-1", event=event)
    finally:
        await client.close()

    assert route.called


@respx.mock
async def test_delete_event_ignores_not_found() -> None:
    respx.delete(f"{EVENTS_URL}/evt-1").mock(return_value=httpx.Response(404))
    client = GoogleCalendarClient(token_provider=_token)

    try:
        await client.delete_event(calendar_id=CALENDAR_ID, event_id="evt-1")
    finally:
        await client.close()


@respx.mock
async def test_rate_limit_is_retryable() -> None:
    respx.get(EVENTS_URL).mock(
        return_value=httpx.Response(429, json={"error": {"message": "quota exceeded"}})
    )
    client = GoogleCalendarClient(token_provider=_token)

    try:
        with pytest.raises(CalendarError) as caught:
            await client.list_events(
                calendar_id=CALENDAR_ID,
                time_min=datetime(2026, 12, 1, 0, 0, tzinfo=TZ),
                time_max=datetime(2026, 12, 2, 0, 0, tzinfo=TZ),
                timezone="America/Sao_Paulo",
            )
    finally:
        await client.close()

    assert caught.value.retryable is True
    assert caught.value.status_code == 429
