"""Google Calendar REST client using a service account."""

from __future__ import annotations

import asyncio
import base64
import binascii
import json
from collections.abc import Awaitable, Callable
from datetime import UTC, date, datetime
from typing import Any
from urllib.parse import quote
from zoneinfo import ZoneInfo

import httpx
import structlog
from pydantic import ValidationError

from app.core.config import Settings
from app.domain.calendar import (
    CalendarError,
    CalendarEvent,
    CalendarEventInput,
    CalendarNotConfigured,
)

logger = structlog.get_logger(__name__)

CALENDAR_SCOPE = "https://www.googleapis.com/auth/calendar"
RETRYABLE_STATUS = {429, 500, 502, 503, 504}
DEFAULT_BASE_URL = "https://www.googleapis.com/calendar/v3"


class GoogleCalendarClient:
    def __init__(
        self,
        *,
        credentials: Any | None = None,
        token_provider: Callable[[], Awaitable[str]] | None = None,
        base_url: str = DEFAULT_BASE_URL,
        timeout_seconds: float = 15.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        if credentials is None and token_provider is None:
            raise CalendarNotConfigured("Google credentials are not configured")
        self._credentials = credentials
        self._token_provider = token_provider
        self._base_url = base_url.rstrip("/")
        self._client = httpx.AsyncClient(
            timeout=timeout_seconds,
            transport=transport,
            headers={"accept": "application/json"},
        )

    async def close(self) -> None:
        await self._client.aclose()

    async def list_events(
        self,
        *,
        calendar_id: str,
        time_min: datetime,
        time_max: datetime,
        timezone: str,
    ) -> list[CalendarEvent]:
        if time_min.tzinfo is None or time_max.tzinfo is None:
            raise CalendarError("timezone-aware datetimes are required")
        url = self._calendar_url(calendar_id, "events")
        params: dict[str, Any] = {
            "timeMin": time_min.astimezone(UTC).isoformat(),
            "timeMax": time_max.astimezone(UTC).isoformat(),
            "singleEvents": "true",
            "orderBy": "startTime",
            "maxResults": 2500,
            "timeZone": timezone,
            "fields": (
                "nextPageToken,"
                "items(id,status,summary,description,start,end,extendedProperties/private)"
            ),
        }

        events: list[CalendarEvent] = []
        while True:
            response = await self._request("GET", url, params=params)
            data = response.json()
            for item in data.get("items", []):
                parsed = _parse_event(item, timezone)
                if parsed is not None:
                    events.append(parsed)

            page_token = data.get("nextPageToken")
            if not page_token:
                break
            params["pageToken"] = page_token

        return events

    async def create_event(self, *, calendar_id: str, event: CalendarEventInput) -> str:
        response = await self._request(
            "POST",
            self._calendar_url(calendar_id, "events"),
            json=_event_body(event),
        )
        event_id = response.json().get("id")
        if not isinstance(event_id, str) or not event_id:
            raise CalendarError("Google Calendar did not return an event id")
        return event_id

    async def update_event(
        self,
        *,
        calendar_id: str,
        event_id: str,
        event: CalendarEventInput,
    ) -> None:
        await self._request(
            "PATCH",
            self._calendar_url(calendar_id, f"events/{quote(event_id, safe='')}"),
            json=_event_body(event),
        )

    async def delete_event(self, *, calendar_id: str, event_id: str) -> None:
        await self._request(
            "DELETE",
            self._calendar_url(calendar_id, f"events/{quote(event_id, safe='')}"),
            allow_status={404, 410},
        )

    def _calendar_url(self, calendar_id: str, suffix: str) -> str:
        return f"{self._base_url}/calendars/{quote(calendar_id, safe='')}/{suffix}"

    async def _request(
        self,
        method: str,
        url: str,
        *,
        allow_status: set[int] | None = None,
        **kwargs: Any,
    ) -> httpx.Response:
        token = await self._access_token()
        try:
            response = await self._client.request(
                method,
                url,
                headers={"authorization": f"Bearer {token}"},
                **kwargs,
            )
        except httpx.TransportError as exc:
            raise CalendarError("network error calling Google Calendar", retryable=True) from exc

        if response.status_code >= 400 and response.status_code not in (allow_status or set()):
            detail = _error_detail(response)
            retryable = response.status_code in RETRYABLE_STATUS
            logger.warning(
                "google_calendar_request_failed",
                status_code=response.status_code,
                retryable=retryable,
            )
            raise CalendarError(
                detail,
                status_code=response.status_code,
                retryable=retryable,
            )

        return response

    async def _access_token(self) -> str:
        if self._token_provider is not None:
            return await self._token_provider()

        credentials = self._credentials
        if credentials is None:
            raise CalendarNotConfigured("Google credentials are not configured")

        if not credentials.valid or credentials.expired:
            from google.auth.transport.requests import Request as GoogleAuthRequest

            await asyncio.to_thread(credentials.refresh, GoogleAuthRequest())

        token = credentials.token
        if not token:
            raise CalendarNotConfigured("Google credentials did not produce a token")
        return str(token)


def load_google_credentials(settings: Settings) -> Any | None:
    from google.oauth2 import service_account

    if settings.google_service_account_json is not None:
        raw = settings.google_service_account_json.get_secret_value().strip()
        try:
            if not raw.startswith("{"):
                raw = base64.b64decode(raw).decode("utf-8")
            info = json.loads(raw)
        except (ValueError, binascii.Error, UnicodeDecodeError) as exc:
            raise CalendarNotConfigured("invalid GOOGLE_SERVICE_ACCOUNT_JSON") from exc
        return service_account.Credentials.from_service_account_info(  # type: ignore[no-untyped-call]
            info,
            scopes=[CALENDAR_SCOPE],
        )

    if settings.google_service_account_file is not None:
        path = settings.google_service_account_file
        if not path.is_file():
            raise CalendarNotConfigured(f"Google service account file not found: {path}")
        return service_account.Credentials.from_service_account_file(  # type: ignore[no-untyped-call]
            str(path),
            scopes=[CALENDAR_SCOPE],
        )

    return None


def build_google_calendar(settings: Settings) -> GoogleCalendarClient | None:
    credentials = load_google_credentials(settings)
    if credentials is None:
        return None
    return GoogleCalendarClient(
        credentials=credentials,
        timeout_seconds=settings.google_calendar_timeout_seconds,
    )


def _event_body(event: CalendarEventInput) -> dict[str, Any]:
    timezone = ZoneInfo(event.timezone)
    start = event.start.astimezone(timezone)
    end = event.end.astimezone(timezone)
    return {
        "summary": event.summary,
        "description": event.description,
        "start": {"dateTime": start.isoformat(), "timeZone": event.timezone},
        "end": {"dateTime": end.isoformat(), "timeZone": event.timezone},
        "extendedProperties": {
            "private": {
                "appointment_id": event.appointment_id,
                "professional_id": event.professional_id,
                "business_slug": event.business_slug,
            }
        },
    }


def _parse_event(item: dict[str, Any], timezone: str) -> CalendarEvent | None:
    if item.get("status") == "cancelled":
        return None

    start = _parse_event_time(item.get("start"), timezone)
    end = _parse_event_time(item.get("end"), timezone)
    if start is None or end is None:
        return None

    private = item.get("extendedProperties", {}).get("private", {})
    if not isinstance(private, dict):
        private = {}

    try:
        return CalendarEvent(
            id=str(item.get("id", "")),
            summary=item.get("summary"),
            description=item.get("description"),
            start=start,
            end=end,
            appointment_id=_optional_str(private.get("appointment_id")),
            professional_id=_optional_str(private.get("professional_id")),
            business_slug=_optional_str(private.get("business_slug")),
        )
    except ValidationError:
        return None


def _parse_event_time(value: Any, timezone: str) -> datetime | None:
    if not isinstance(value, dict):
        return None

    raw_datetime = value.get("dateTime")
    if isinstance(raw_datetime, str):
        parsed = datetime.fromisoformat(raw_datetime)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=ZoneInfo(timezone))
        return parsed

    raw_date = value.get("date")
    if isinstance(raw_date, str):
        day = date.fromisoformat(raw_date)
        return datetime.combine(day, datetime.min.time(), tzinfo=ZoneInfo(timezone))

    return None


def _optional_str(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


def _error_detail(response: httpx.Response) -> str:
    try:
        error = response.json().get("error", {})
    except ValueError:
        return response.text[:300]

    if isinstance(error, dict):
        message = error.get("message")
        if isinstance(message, str):
            return message[:500]
    return "Google Calendar request failed"
