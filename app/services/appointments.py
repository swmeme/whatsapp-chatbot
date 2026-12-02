"""Appointment booking, availability, rescheduling and cancellation."""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import structlog
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Appointment
from app.domain.business import BusinessConfig, Professional, Service
from app.domain.calendar import (
    CalendarEventInput,
    CalendarGateway,
    CalendarNotConfigured,
)
from app.services.availability import (
    MAX_AVAILABILITY_DAYS,
    AvailabilityError,
    AvailabilitySlot,
    BusyInterval,
    compute_availability,
)
from app.services.locks import professional_locks

logger = structlog.get_logger(__name__)

CONFIRMED = "confirmed"
CANCELLED = "cancelled"
PENDING_SYNC = "pending"
SYNCED = "synced"
SYNC_FAILED = "failed"
NOT_CONFIGURED = "not_configured"
CALENDAR_CLEANUP_JOB = "calendar_cleanup"


class AppointmentError(Exception):
    pass


class SlotUnavailable(AppointmentError):
    pass


class AppointmentNotFound(AppointmentError):
    pass


class ServiceNotFound(AppointmentError):
    pass


class ProfessionalNotAvailable(AppointmentError):
    pass


def get_service(business: BusinessConfig, service_id: str) -> Service:
    for service in business.services:
        if service.id == service_id:
            return service
    raise ServiceNotFound(f"service not found: {service_id}")


def get_professional(business: BusinessConfig, professional_id: str) -> Professional:
    for professional in business.professionals:
        if professional.id == professional_id:
            return professional
    raise ProfessionalNotAvailable(f"professional not found: {professional_id}")


async def get_appointment(
    session: AsyncSession,
    *,
    business_slug: str,
    appointment_id: str,
) -> Appointment:
    appointment = await session.scalar(
        select(Appointment).where(
            Appointment.business_slug == business_slug,
            Appointment.id == appointment_id,
        )
    )
    if appointment is None:
        raise AppointmentNotFound(f"appointment not found: {appointment_id}")
    return appointment


async def list_customer_appointments(
    session: AsyncSession,
    *,
    business_slug: str,
    customer_wa_id: str,
    include_cancelled: bool = False,
) -> list[Appointment]:
    statement = select(Appointment).where(
        Appointment.business_slug == business_slug,
        Appointment.customer_wa_id == customer_wa_id,
    )
    if not include_cancelled:
        statement = statement.where(Appointment.status == CONFIRMED)
    statement = statement.order_by(Appointment.starts_at)
    result = await session.scalars(statement)
    return list(result)


async def collect_busy(
    session: AsyncSession,
    calendar: CalendarGateway | None,
    business: BusinessConfig,
    *,
    start_date: date,
    end_date: date,
    exclude_appointment_id: str | None = None,
) -> list[BusyInterval]:
    if start_date > end_date:
        raise AvailabilityError("start_date must not be after end_date")
    if (end_date - start_date).days > MAX_AVAILABILITY_DAYS:
        raise AvailabilityError(f"date range must be at most {MAX_AVAILABILITY_DAYS} days")

    timezone = ZoneInfo(business.timezone)
    range_start = datetime.combine(start_date, time.min, tzinfo=timezone)
    range_end = datetime.combine(end_date + timedelta(days=1), time.min, tzinfo=timezone)

    statement = select(Appointment).where(
        Appointment.business_slug == business.slug,
        Appointment.status == CONFIRMED,
        Appointment.starts_at < range_end.astimezone(UTC),
        Appointment.ends_at > range_start.astimezone(UTC),
    )
    if exclude_appointment_id is not None:
        statement = statement.where(Appointment.id != exclude_appointment_id)

    rows = await session.scalars(statement)
    busy = [
        BusyInterval(
            start=row.starts_at,
            end=row.ends_at,
            professional_id=row.professional_id,
        )
        for row in rows
    ]

    if business.google_calendar_id is None:
        return busy
    if calendar is None:
        raise CalendarNotConfigured(
            f"business {business.slug} has a calendar configured but no client"
        )

    events = await calendar.list_events(
        calendar_id=business.google_calendar_id,
        time_min=range_start,
        time_max=range_end,
        timezone=business.timezone,
    )
    for event in events:
        if exclude_appointment_id is not None and event.appointment_id == exclude_appointment_id:
            continue
        if (
            event.business_slug is not None and event.business_slug != business.slug
        ) or event.appointment_id is None:
            busy.append(BusyInterval(start=event.start, end=event.end, professional_id=None))
        else:
            busy.append(
                BusyInterval(
                    start=event.start,
                    end=event.end,
                    professional_id=event.professional_id,
                )
            )

    return busy


async def list_availability(
    session: AsyncSession,
    calendar: CalendarGateway | None,
    business: BusinessConfig,
    *,
    service_id: str,
    start_date: date,
    end_date: date,
    now: datetime | None = None,
    professional_ids: list[str] | None = None,
) -> list[AvailabilitySlot]:
    service = get_service(business, service_id)
    busy = await collect_busy(
        session,
        calendar,
        business,
        start_date=start_date,
        end_date=end_date,
    )
    return compute_availability(
        business,
        service,
        start_date=start_date,
        end_date=end_date,
        busy=busy,
        now=now,
        professional_ids=professional_ids,
    )


async def book_appointment(
    session: AsyncSession,
    calendar: CalendarGateway | None,
    business: BusinessConfig,
    *,
    service_id: str,
    professional_id: str,
    start: datetime,
    customer_wa_id: str,
    customer_name: str,
    notes: str | None = None,
    payment_status: str = "not_required",
    payment_amount_cents: int | None = None,
    payment_method: str | None = None,
    now: datetime | None = None,
) -> Appointment:
    service = get_service(business, service_id)
    professional = get_professional(business, professional_id)
    if professional_id not in service.professional_ids:
        raise ProfessionalNotAvailable(
            f"professional {professional_id} does not perform service {service_id}"
        )
    if not customer_wa_id.isdigit():
        raise AppointmentError("customer WhatsApp id must contain only digits")
    clean_name = customer_name.strip()
    if not clean_name:
        raise AppointmentError("customer name is required")

    timezone = ZoneInfo(business.timezone)
    start_local = _to_local(start, timezone)

    async with professional_locks(business.slug, [professional_id]):
        return await _book_locked(
            session,
            calendar,
            business,
            service=service,
            professional=professional,
            start_local=start_local,
            customer_wa_id=customer_wa_id,
            customer_name=clean_name,
            notes=notes,
            now=now or datetime.now(UTC),
            payment_status=payment_status,
            payment_amount_cents=payment_amount_cents,
            payment_method=payment_method,
        )


async def _book_locked(
    session: AsyncSession,
    calendar: CalendarGateway | None,
    business: BusinessConfig,
    *,
    service: Service,
    professional: Professional,
    start_local: datetime,
    customer_wa_id: str,
    customer_name: str,
    notes: str | None,
    now: datetime,
    payment_status: str,
    payment_amount_cents: int | None,
    payment_method: str | None,
) -> Appointment:
    day = start_local.date()
    busy = await collect_busy(
        session,
        calendar,
        business,
        start_date=day,
        end_date=day,
    )
    slots = compute_availability(
        business,
        service,
        start_date=day,
        end_date=day,
        busy=busy,
        now=now,
        professional_ids=[professional.id],
    )
    if not any(
        slot.start == start_local and professional.id in slot.professional_ids for slot in slots
    ):
        raise SlotUnavailable("requested slot is not available")

    end_local = start_local + timedelta(minutes=service.duration_minutes)
    appointment = Appointment(
        business_slug=business.slug,
        professional_id=professional.id,
        service_id=service.id,
        customer_wa_id=customer_wa_id,
        customer_name=customer_name,
        starts_at=start_local.astimezone(UTC),
        ends_at=end_local.astimezone(UTC),
        status=CONFIRMED,
        calendar_sync_status=PENDING_SYNC,
        notes=notes,
        payment_status=payment_status,
        payment_amount_cents=payment_amount_cents,
        payment_method=payment_method,
    )
    session.add(appointment)
    try:
        await session.flush()
    except IntegrityError as exc:
        await session.rollback()
        raise SlotUnavailable("requested slot was just taken") from exc

    # Commit the local reservation first so the slot is not offered again while
    # the Google request is in flight. If Google fails, the row is cancelled.
    await session.commit()

    if business.google_calendar_id is None:
        appointment.calendar_sync_status = NOT_CONFIGURED
        await session.commit()
        return appointment

    if calendar is None:
        appointment.status = CANCELLED
        appointment.calendar_sync_status = SYNC_FAILED
        await session.commit()
        raise CalendarNotConfigured(
            f"business {business.slug} has a calendar configured but no client"
        )

    event = _build_event(business, service, professional, appointment)
    try:
        event_id = await calendar.create_event(
            calendar_id=business.google_calendar_id,
            event=event,
        )
    except Exception:
        appointment.status = CANCELLED
        appointment.calendar_sync_status = SYNC_FAILED
        await session.commit()
        raise

    appointment.calendar_event_id = event_id
    appointment.calendar_sync_status = SYNCED
    await session.commit()
    logger.info(
        "appointment_booked",
        business_slug=business.slug,
        appointment_id=appointment.id,
        professional_id=professional.id,
    )
    return appointment


async def reschedule_appointment(
    session: AsyncSession,
    calendar: CalendarGateway | None,
    business: BusinessConfig,
    *,
    appointment_id: str,
    new_start: datetime,
    professional_id: str | None = None,
    now: datetime | None = None,
) -> Appointment:
    appointment = await get_appointment(
        session,
        business_slug=business.slug,
        appointment_id=appointment_id,
    )
    if appointment.status != CONFIRMED:
        raise AppointmentError("only confirmed appointments can be rescheduled")

    service = get_service(business, appointment.service_id)
    new_professional_id = professional_id or appointment.professional_id
    new_professional = get_professional(business, new_professional_id)
    if new_professional_id not in service.professional_ids:
        raise ProfessionalNotAvailable(
            f"professional {new_professional_id} does not perform service {service.id}"
        )

    timezone = ZoneInfo(business.timezone)
    start_local = _to_local(new_start, timezone)
    professional_ids = {appointment.professional_id, new_professional_id}

    async with professional_locks(business.slug, professional_ids):
        return await _reschedule_locked(
            session,
            calendar,
            business,
            appointment=appointment,
            service=service,
            professional=new_professional,
            start_local=start_local,
            now=now or datetime.now(UTC),
        )


async def _reschedule_locked(
    session: AsyncSession,
    calendar: CalendarGateway | None,
    business: BusinessConfig,
    *,
    appointment: Appointment,
    service: Service,
    professional: Professional,
    start_local: datetime,
    now: datetime,
) -> Appointment:
    if business.google_calendar_id is not None and calendar is None:
        raise CalendarNotConfigured(
            f"business {business.slug} has a calendar configured but no client"
        )

    day = start_local.date()
    busy = await collect_busy(
        session,
        calendar,
        business,
        start_date=day,
        end_date=day,
        exclude_appointment_id=appointment.id,
    )
    slots = compute_availability(
        business,
        service,
        start_date=day,
        end_date=day,
        busy=busy,
        now=now,
        professional_ids=[professional.id],
    )
    if not any(
        slot.start == start_local and professional.id in slot.professional_ids for slot in slots
    ):
        raise SlotUnavailable("requested slot is not available")

    end_local = start_local + timedelta(minutes=service.duration_minutes)
    appointment.professional_id = professional.id
    appointment.starts_at = start_local.astimezone(UTC)
    appointment.ends_at = end_local.astimezone(UTC)
    appointment.calendar_sync_status = PENDING_SYNC

    if business.google_calendar_id is None:
        appointment.calendar_sync_status = NOT_CONFIGURED
        await session.commit()
        return appointment

    if business.google_calendar_id is not None:
        if calendar is None:
            raise CalendarNotConfigured(
                f"business {business.slug} has a calendar configured but no client"
            )
        event = _build_event(business, service, professional, appointment)
        try:
            if appointment.calendar_event_id:
                await calendar.update_event(
                    calendar_id=business.google_calendar_id,
                    event_id=appointment.calendar_event_id,
                    event=event,
                )
            else:
                appointment.calendar_event_id = await calendar.create_event(
                    calendar_id=business.google_calendar_id,
                    event=event,
                )
        except Exception:
            await session.rollback()
            raise

        appointment.calendar_sync_status = SYNCED
        await session.commit()
        logger.info(
            "appointment_rescheduled",
            business_slug=business.slug,
            appointment_id=appointment.id,
            professional_id=professional.id,
        )
        return appointment

    appointment.calendar_sync_status = NOT_CONFIGURED
    await session.commit()
    return appointment


async def cancel_appointment(
    session: AsyncSession,
    calendar: CalendarGateway | None,
    business: BusinessConfig,
    *,
    appointment_id: str,
) -> Appointment:
    appointment = await get_appointment(
        session,
        business_slug=business.slug,
        appointment_id=appointment_id,
    )
    if appointment.status == CANCELLED:
        return appointment

    if appointment.calendar_event_id and business.google_calendar_id is not None:
        if calendar is None:
            raise CalendarNotConfigured(
                f"business {business.slug} has a calendar configured but no client"
            )
        await calendar.delete_event(
            calendar_id=business.google_calendar_id,
            event_id=appointment.calendar_event_id,
        )

    appointment.status = CANCELLED
    await session.commit()
    logger.info(
        "appointment_cancelled",
        business_slug=business.slug,
        appointment_id=appointment.id,
    )
    return appointment


def _build_event(
    business: BusinessConfig,
    service: Service,
    professional: Professional,
    appointment: Appointment,
) -> CalendarEventInput:
    description = "\n".join(
        [
            f"Serviço: {service.name}",
            f"Profissional: {professional.name}",
            f"Cliente: {appointment.customer_name}",
            f"WhatsApp: {appointment.customer_wa_id}",
            f"Local: {business.address}",
            f"Agendamento: {appointment.id}",
        ]
    )
    return CalendarEventInput(
        summary=f"{service.name} - {appointment.customer_name}",
        description=description,
        start=appointment.starts_at,
        end=appointment.ends_at,
        timezone=business.timezone,
        appointment_id=appointment.id,
        professional_id=professional.id,
        business_slug=business.slug,
    )


def _to_local(value: datetime, timezone: ZoneInfo) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone)
    return value.astimezone(timezone)
