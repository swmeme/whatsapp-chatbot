"""Availability calculation with per-professional conflicts."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from app.domain.business import (
    BusinessConfig,
    Professional,
    Service,
    TimeRange,
    Weekday,
)

MAX_AVAILABILITY_DAYS = 31
WEEKDAYS = [
    Weekday.monday,
    Weekday.tuesday,
    Weekday.wednesday,
    Weekday.thursday,
    Weekday.friday,
    Weekday.saturday,
    Weekday.sunday,
]


class AvailabilityError(ValueError):
    pass


@dataclass(frozen=True)
class BusyInterval:
    """A blocked interval. ``professional_id=None`` blocks every professional."""

    start: datetime
    end: datetime
    professional_id: str | None


@dataclass(frozen=True)
class AvailabilitySlot:
    start: datetime
    end: datetime
    professional_ids: tuple[str, ...]


def compute_availability(
    business: BusinessConfig,
    service: Service,
    *,
    start_date: date,
    end_date: date,
    busy: Sequence[BusyInterval],
    now: datetime | None = None,
    professional_ids: Sequence[str] | None = None,
) -> list[AvailabilitySlot]:
    if start_date > end_date:
        raise AvailabilityError("start_date must not be after end_date")
    if (end_date - start_date).days > MAX_AVAILABILITY_DAYS:
        raise AvailabilityError(f"date range must be at most {MAX_AVAILABILITY_DAYS} days")

    timezone = ZoneInfo(business.timezone)
    now_local = _to_timezone(now or datetime.now(UTC), timezone)
    professionals = _select_professionals(business, service, professional_ids)
    busy_local = [
        BusyInterval(
            start=_to_timezone(interval.start, timezone),
            end=_to_timezone(interval.end, timezone),
            professional_id=interval.professional_id,
        )
        for interval in busy
    ]

    earliest = now_local + timedelta(minutes=business.min_notice_minutes)
    last_day = now_local.date() + timedelta(days=business.max_advance_days)
    duration = timedelta(minutes=service.duration_minutes)
    buffer = timedelta(minutes=business.buffer_minutes)
    step = timedelta(minutes=business.slot_interval_minutes)

    slots: dict[tuple[datetime, datetime], set[str]] = {}
    day = start_date
    while day <= end_date:
        if day <= last_day:
            weekday = WEEKDAYS[day.weekday()]
            business_ranges = business.business_hours.get(weekday, [])
            for professional in professionals:
                professional_ranges = (
                    business_ranges
                    if professional.working_hours is None
                    else professional.working_hours.get(weekday, [])
                )
                for business_range in business_ranges:
                    for professional_range in professional_ranges:
                        window = _intersect(business_range, professional_range)
                        if window is None:
                            continue
                        _add_window_slots(
                            slots=slots,
                            day=day,
                            open_time=window[0],
                            close_time=window[1],
                            timezone=timezone,
                            professional=professional,
                            busy=busy_local,
                            duration=duration,
                            buffer=buffer,
                            step=step,
                            earliest=earliest,
                        )
        day += timedelta(days=1)

    return [
        AvailabilitySlot(start=start, end=end, professional_ids=tuple(sorted(ids)))
        for (start, end), ids in sorted(slots.items(), key=lambda item: item[0][0])
    ]


def _add_window_slots(
    *,
    slots: dict[tuple[datetime, datetime], set[str]],
    day: date,
    open_time: time,
    close_time: time,
    timezone: ZoneInfo,
    professional: Professional,
    busy: Sequence[BusyInterval],
    duration: timedelta,
    buffer: timedelta,
    step: timedelta,
    earliest: datetime,
) -> None:
    window_start = datetime.combine(day, open_time, tzinfo=timezone)
    window_end = datetime.combine(day, close_time, tzinfo=timezone)
    cursor = window_start
    while True:
        slot_end = cursor + duration
        if slot_end + buffer > window_end:
            break
        if cursor >= earliest and not _conflicts(
            cursor,
            slot_end,
            professional.id,
            busy,
            buffer,
        ):
            slots.setdefault((cursor, slot_end), set()).add(professional.id)
        cursor += step


def _conflicts(
    start: datetime,
    end: datetime,
    professional_id: str,
    busy: Sequence[BusyInterval],
    buffer: timedelta,
) -> bool:
    for interval in busy:
        if interval.professional_id is not None and interval.professional_id != professional_id:
            continue
        if start < interval.end + buffer and end + buffer > interval.start:
            return True
    return False


def _select_professionals(
    business: BusinessConfig,
    service: Service,
    professional_ids: Sequence[str] | None,
) -> list[Professional]:
    by_id = {professional.id: professional for professional in business.professionals}
    requested = list(professional_ids) if professional_ids is not None else service.professional_ids

    selected: list[Professional] = []
    for professional_id in requested:
        professional = by_id.get(professional_id)
        if professional is None:
            raise AvailabilityError(f"unknown professional: {professional_id}")
        if professional_id not in service.professional_ids:
            raise AvailabilityError(
                f"professional {professional_id} does not perform service {service.id}"
            )
        selected.append(professional)
    if not selected:
        raise AvailabilityError("no professionals selected")
    return selected


def _intersect(first: TimeRange, second: TimeRange) -> tuple[time, time] | None:
    start = max(first.open, second.open)
    end = min(first.close, second.close)
    if start >= end:
        return None
    return start, end


def _to_timezone(value: datetime, timezone: ZoneInfo) -> datetime:
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(timezone)
