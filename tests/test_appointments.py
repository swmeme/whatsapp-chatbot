from __future__ import annotations

import asyncio
from datetime import UTC, date, datetime, time
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from tests.fakes import FakeCalendar

from app.db.models import Appointment
from app.domain.business import BusinessConfig
from app.domain.calendar import CalendarError, CalendarEvent
from app.services.appointments import (
    ProfessionalNotAvailable,
    SlotUnavailable,
    book_appointment,
    cancel_appointment,
    list_availability,
    reschedule_appointment,
)

TZ = ZoneInfo("America/Sao_Paulo")
MONDAY = date(2026, 11, 30)
TUESDAY = date(2026, 12, 1)
NOW = datetime(2026, 11, 30, 6, 0, tzinfo=TZ)
WA_ID = "5511999999999"


def _at(day: date, hour: int, minute: int = 0) -> datetime:
    return datetime.combine(day, time(hour, minute), tzinfo=TZ)


async def _book(
    factory: async_sessionmaker[AsyncSession],
    calendar: FakeCalendar | None,
    business: BusinessConfig,
    *,
    professional_id: str = "joao",
    service_id: str = "corte-masculino",
    start: datetime | None = None,
) -> Appointment:
    async with factory() as session:
        return await book_appointment(
            session,
            calendar,
            business,
            service_id=service_id,
            professional_id=professional_id,
            start=start or _at(TUESDAY, 9),
            customer_wa_id=WA_ID,
            customer_name="Ana",
            now=NOW,
        )


async def test_booking_persists_and_syncs_calendar(
    session_factory: async_sessionmaker[AsyncSession],
    business: BusinessConfig,
) -> None:
    calendar = FakeCalendar()

    appointment = await _book(session_factory, calendar, business)

    assert appointment.status == "confirmed"
    assert appointment.calendar_sync_status == "synced"
    assert appointment.calendar_event_id == "fake-event-1"
    assert appointment.starts_at == _at(TUESDAY, 9).astimezone(UTC)

    event_id, event = calendar.created[0]
    assert event_id == appointment.calendar_event_id
    assert event.appointment_id == appointment.id
    assert event.professional_id == "joao"
    assert event.business_slug == business.slug


async def test_same_slot_is_allowed_for_different_professionals(
    session_factory: async_sessionmaker[AsyncSession],
    business: BusinessConfig,
) -> None:
    calendar = FakeCalendar()

    joao = await _book(session_factory, calendar, business, professional_id="joao")
    maria = await _book(session_factory, calendar, business, professional_id="maria")

    assert joao.status == "confirmed"
    assert maria.status == "confirmed"
    assert len(calendar.created) == 2


async def test_same_slot_is_rejected_for_the_same_professional(
    session_factory: async_sessionmaker[AsyncSession],
    business: BusinessConfig,
) -> None:
    calendar = FakeCalendar()
    await _book(session_factory, calendar, business, professional_id="joao")

    with pytest.raises(SlotUnavailable):
        await _book(session_factory, calendar, business, professional_id="joao")


async def test_external_event_blocks_all_professionals(
    session_factory: async_sessionmaker[AsyncSession],
    business: BusinessConfig,
) -> None:
    external = CalendarEvent(
        id="external-1",
        start=_at(TUESDAY, 10),
        end=_at(TUESDAY, 10, 30),
    )
    calendar = FakeCalendar(events=[external])

    with pytest.raises(SlotUnavailable):
        await _book(
            session_factory,
            calendar,
            business,
            professional_id="joao",
            start=_at(TUESDAY, 10),
        )
    with pytest.raises(SlotUnavailable):
        await _book(
            session_factory,
            calendar,
            business,
            professional_id="maria",
            start=_at(TUESDAY, 10),
        )


async def test_professional_event_blocks_only_that_professional(
    session_factory: async_sessionmaker[AsyncSession],
    business: BusinessConfig,
) -> None:
    other = CalendarEvent(
        id="other-1",
        start=_at(TUESDAY, 10),
        end=_at(TUESDAY, 10, 30),
        appointment_id="other-appointment",
        professional_id="joao",
        business_slug=business.slug,
    )
    calendar = FakeCalendar(events=[other])

    with pytest.raises(SlotUnavailable):
        await _book(
            session_factory,
            calendar,
            business,
            professional_id="joao",
            start=_at(TUESDAY, 10),
        )

    appointment = await _book(
        session_factory,
        calendar,
        business,
        professional_id="maria",
        start=_at(TUESDAY, 10),
    )
    assert appointment.status == "confirmed"


async def test_reschedule_rejects_conflict_and_moves_calendar_event(
    session_factory: async_sessionmaker[AsyncSession],
    business: BusinessConfig,
) -> None:
    calendar = FakeCalendar()
    joao = await _book(session_factory, calendar, business, professional_id="joao")
    await _book(
        session_factory,
        calendar,
        business,
        professional_id="joao",
        start=_at(TUESDAY, 10),
    )

    async with session_factory() as session:
        with pytest.raises(SlotUnavailable):
            await reschedule_appointment(
                session,
                calendar,
                business,
                appointment_id=joao.id,
                new_start=_at(TUESDAY, 10),
                now=NOW,
            )

    async with session_factory() as session:
        moved = await reschedule_appointment(
            session,
            calendar,
            business,
            appointment_id=joao.id,
            new_start=_at(TUESDAY, 11),
            now=NOW,
        )

    assert moved.starts_at == _at(TUESDAY, 11).astimezone(UTC)
    assert moved.status == "confirmed"
    assert calendar.updated
    event_id, event = calendar.updated[-1]
    assert event_id == moved.calendar_event_id
    assert event.start == _at(TUESDAY, 11)

    async with session_factory() as session:
        slots = await list_availability(
            session,
            calendar,
            business,
            service_id="corte-masculino",
            start_date=TUESDAY,
            end_date=TUESDAY,
            now=NOW,
            professional_ids=["joao"],
        )
    assert "09:00" in {slot.start.strftime("%H:%M") for slot in slots}


async def test_cancel_frees_slot_and_is_idempotent(
    session_factory: async_sessionmaker[AsyncSession],
    business: BusinessConfig,
) -> None:
    calendar = FakeCalendar()
    appointment = await _book(session_factory, calendar, business)

    async with session_factory() as session:
        cancelled = await cancel_appointment(
            session,
            calendar,
            business,
            appointment_id=appointment.id,
        )
    assert cancelled.status == "cancelled"
    assert appointment.calendar_event_id in calendar.deleted

    async with session_factory() as session:
        again = await cancel_appointment(
            session,
            calendar,
            business,
            appointment_id=appointment.id,
        )
    assert again.status == "cancelled"
    assert calendar.deleted.count(appointment.calendar_event_id) == 1

    async with session_factory() as session:
        slots = await list_availability(
            session,
            calendar,
            business,
            service_id="corte-masculino",
            start_date=TUESDAY,
            end_date=TUESDAY,
            now=NOW,
            professional_ids=["joao"],
        )
    assert "09:00" in {slot.start.strftime("%H:%M") for slot in slots}


async def test_calendar_failure_cancels_local_booking(
    session_factory: async_sessionmaker[AsyncSession],
    business: BusinessConfig,
) -> None:
    calendar = FakeCalendar(fail_create=True)

    with pytest.raises(CalendarError):
        await _book(session_factory, calendar, business)

    async with session_factory() as session:
        appointment = await session.scalar(select(Appointment))

    assert appointment is not None
    assert appointment.status == "cancelled"
    assert appointment.calendar_sync_status == "failed"

    async with session_factory() as session:
        slots = await list_availability(
            session,
            calendar,
            business,
            service_id="corte-masculino",
            start_date=TUESDAY,
            end_date=TUESDAY,
            now=NOW,
        )
    assert "09:00" in {slot.start.strftime("%H:%M") for slot in slots}


async def test_business_without_calendar_books_locally(
    session_factory: async_sessionmaker[AsyncSession],
    business: BusinessConfig,
) -> None:
    offline = business.model_copy(update={"google_calendar_id": None})

    appointment = await _book(session_factory, None, offline)

    assert appointment.status == "confirmed"
    assert appointment.calendar_sync_status == "not_configured"


async def test_service_not_offered_by_professional_is_rejected(
    session_factory: async_sessionmaker[AsyncSession],
    business: BusinessConfig,
) -> None:
    calendar = FakeCalendar()

    with pytest.raises(ProfessionalNotAvailable):
        await _book(
            session_factory,
            calendar,
            business,
            professional_id="maria",
            service_id="barba",
        )


async def test_concurrent_bookings_do_not_double_book(
    session_factory: async_sessionmaker[AsyncSession],
    business: BusinessConfig,
) -> None:
    calendar = FakeCalendar()

    async def attempt() -> Appointment:
        async with session_factory() as session:
            return await book_appointment(
                session,
                calendar,
                business,
                service_id="corte-masculino",
                professional_id="joao",
                start=_at(TUESDAY, 9),
                customer_wa_id=WA_ID,
                customer_name="Ana",
                now=NOW,
            )

    results = await asyncio.gather(attempt(), attempt(), return_exceptions=True)

    successes = [item for item in results if isinstance(item, Appointment)]
    failures = [item for item in results if isinstance(item, SlotUnavailable)]
    assert len(successes) == 1
    assert len(failures) == 1
