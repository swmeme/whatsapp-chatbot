from datetime import date, datetime, time
from zoneinfo import ZoneInfo

import pytest

from app.domain.business import BusinessConfig
from app.services.availability import (
    AvailabilityError,
    BusyInterval,
    compute_availability,
)

TZ = ZoneInfo("America/Sao_Paulo")
MONDAY = date(2026, 11, 30)
TUESDAY = date(2026, 12, 1)
NOW = datetime(2026, 11, 30, 6, 0, tzinfo=TZ)


def _service(business: BusinessConfig, service_id: str = "corte-masculino"):
    return next(service for service in business.services if service.id == service_id)


def _at(day: date, hour: int, minute: int = 0) -> datetime:
    return datetime.combine(day, time(hour, minute), tzinfo=TZ)


def _starts(slots) -> set[str]:
    return {slot.start.strftime("%H:%M") for slot in slots}


def _slot_at(slots, value: str):
    return next((slot for slot in slots if slot.start.strftime("%H:%M") == value), None)


def test_monday_slots_respect_business_and_professional_hours(
    business: BusinessConfig,
) -> None:
    slots = compute_availability(
        business,
        _service(business),
        start_date=MONDAY,
        end_date=MONDAY,
        busy=[],
        now=NOW,
    )
    starts = _starts(slots)

    assert "09:00" in starts
    assert "11:15" in starts
    assert "11:30" not in starts
    assert "13:00" in starts
    assert "18:15" in starts
    assert "18:30" not in starts


def test_professional_without_hours_has_no_slots(business: BusinessConfig) -> None:
    slots = compute_availability(
        business,
        _service(business),
        start_date=MONDAY,
        end_date=MONDAY,
        busy=[],
        now=NOW,
        professional_ids=["maria"],
    )

    assert slots == []


def test_same_slot_is_offered_for_different_professionals(
    business: BusinessConfig,
) -> None:
    slots = compute_availability(
        business,
        _service(business),
        start_date=TUESDAY,
        end_date=TUESDAY,
        busy=[],
        now=NOW,
    )

    slot = _slot_at(slots, "09:00")
    assert slot is not None
    assert slot.professional_ids == ("joao", "maria")


def test_external_event_blocks_all_professionals(business: BusinessConfig) -> None:
    busy = [BusyInterval(start=_at(TUESDAY, 10), end=_at(TUESDAY, 10, 30), professional_id=None)]
    slots = compute_availability(
        business,
        _service(business),
        start_date=TUESDAY,
        end_date=TUESDAY,
        busy=busy,
        now=NOW,
    )
    starts = _starts(slots)

    assert "10:00" not in starts
    assert "10:15" not in starts
    assert "10:30" not in starts
    assert "10:45" in starts


def test_professional_event_blocks_only_that_professional(
    business: BusinessConfig,
) -> None:
    busy = [BusyInterval(start=_at(TUESDAY, 10), end=_at(TUESDAY, 10, 30), professional_id="joao")]
    slots = compute_availability(
        business,
        _service(business),
        start_date=TUESDAY,
        end_date=TUESDAY,
        busy=busy,
        now=NOW,
    )

    slot = _slot_at(slots, "10:00")
    assert slot is not None
    assert slot.professional_ids == ("maria",)


def test_buffer_blocks_the_next_slot(business: BusinessConfig) -> None:
    busy = [BusyInterval(start=_at(TUESDAY, 9), end=_at(TUESDAY, 9, 30), professional_id="joao")]
    slots = compute_availability(
        business,
        _service(business),
        start_date=TUESDAY,
        end_date=TUESDAY,
        busy=busy,
        now=NOW,
        professional_ids=["joao"],
    )
    starts = _starts(slots)

    assert "09:30" not in starts
    assert "09:45" in starts


def test_minimum_notice_is_applied(business: BusinessConfig) -> None:
    now = datetime(2026, 11, 30, 8, 0, tzinfo=TZ)
    slots = compute_availability(
        business,
        _service(business),
        start_date=MONDAY,
        end_date=MONDAY,
        busy=[],
        now=now,
    )
    starts = _starts(slots)

    assert "09:00" not in starts
    assert "10:00" in starts


def test_maximum_advance_is_applied(business: BusinessConfig) -> None:
    slots = compute_availability(
        business,
        _service(business),
        start_date=date(2027, 2, 1),
        end_date=date(2027, 2, 1),
        busy=[],
        now=NOW,
    )

    assert slots == []


def test_date_range_over_limit_is_rejected(business: BusinessConfig) -> None:
    with pytest.raises(AvailabilityError):
        compute_availability(
            business,
            _service(business),
            start_date=MONDAY,
            end_date=date(2027, 1, 2),
            busy=[],
            now=NOW,
        )


def test_unknown_professional_is_rejected(business: BusinessConfig) -> None:
    with pytest.raises(AvailabilityError):
        compute_availability(
            business,
            _service(business),
            start_date=TUESDAY,
            end_date=TUESDAY,
            busy=[],
            now=NOW,
            professional_ids=["inexistente"],
        )
