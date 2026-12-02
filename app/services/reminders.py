"""Day-before and 30-minute appointment reminders."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Appointment
from app.domain.business import BusinessConfig
from app.services.business_config import BusinessRegistry
from app.services.conversations import as_utc, get_conversation
from app.services.outbox import (
    TemplateOutbound,
    TextOutbound,
    WindowClosedError,
    enqueue_outbound,
)

logger = structlog.get_logger(__name__)


@dataclass
class ReminderResult:
    day_before: int = 0
    thirty_minutes: int = 0
    window_closed: int = 0


async def send_due_reminders(
    session: AsyncSession,
    registry: BusinessRegistry,
    *,
    now: datetime | None = None,
) -> ReminderResult:
    current_time = now or datetime.now(UTC)
    result = ReminderResult()
    businesses = registry.load_all()

    for business in businesses.values():
        timezone = ZoneInfo(business.timezone)
        local_now = current_time.astimezone(timezone)
        appointments = await session.scalars(
            select(Appointment).where(
                Appointment.business_slug == business.slug,
                Appointment.status == "confirmed",
                Appointment.starts_at >= current_time - timedelta(hours=1),
                Appointment.starts_at <= current_time + timedelta(days=2),
            )
        )
        for appointment in appointments:
            starts_at = as_utc(appointment.starts_at).astimezone(timezone)
            service = next(
                (item for item in business.services if item.id == appointment.service_id),
                None,
            )
            service_name = service.name if service else appointment.service_id
            customer_name = appointment.customer_name or "cliente"

            if (
                appointment.reminder_day_before_sent_at is None
                and starts_at.date() == local_now.date() + timedelta(days=1)
                and local_now.hour >= 12
            ):
                sent = await _send_reminder(
                    session,
                    business,
                    appointment,
                    kind="day_before",
                    text=(
                        f"Olá, {customer_name}! Passando para confirmar seu {service_name} "
                        f"amanhã às {starts_at:%H:%M}. Responda CONFIRMO ou avise se vai atrasar."
                    ),
                    template_name=business.reminder_day_before_template,
                    dedupe_key=f"reminder-day:{appointment.id}",
                    parameters=[customer_name, service_name, f"amanhã às {starts_at:%H:%M}"],
                )
                appointment.reminder_day_before_sent_at = current_time
                if sent:
                    result.day_before += 1
                else:
                    result.window_closed += 1

            delta = starts_at - local_now
            if appointment.reminder_30m_sent_at is None and timedelta(0) <= delta <= timedelta(
                minutes=30
            ):
                sent = await _send_reminder(
                    session,
                    business,
                    appointment,
                    kind="thirty_minutes",
                    text=(
                        f"Olá, {customer_name}! Seu {service_name} é às {starts_at:%H:%M}, "
                        "em 30 minutos. Responda CONFIRMO ou avise se vai atrasar."
                    ),
                    template_name=business.reminder_30m_template,
                    dedupe_key=f"reminder-30m:{appointment.id}",
                    parameters=[customer_name, service_name, f"{starts_at:%H:%M}"],
                )
                appointment.reminder_30m_sent_at = current_time
                if sent:
                    result.thirty_minutes += 1
                else:
                    result.window_closed += 1

    await session.flush()
    logger.info(
        "reminders_processed",
        day_before=result.day_before,
        thirty_minutes=result.thirty_minutes,
        window_closed=result.window_closed,
    )
    return result


async def _send_reminder(
    session: AsyncSession,
    business: BusinessConfig,
    appointment: Appointment,
    *,
    kind: str,
    text: str,
    template_name: str | None,
    dedupe_key: str,
    parameters: list[str],
) -> bool:
    message: TemplateOutbound | TextOutbound
    if template_name:
        message = TemplateOutbound(
            name=template_name,
            language="pt_BR",
            components=[
                {
                    "type": "body",
                    "parameters": [{"type": "text", "text": parameter} for parameter in parameters],
                }
            ],
        )
    else:
        message = TextOutbound(body=text)

    conversation = await get_conversation(
        session,
        business_slug=business.slug,
        wa_id=appointment.customer_wa_id,
    )
    if conversation is None and isinstance(message, TextOutbound):
        logger.warning(
            "reminder_without_conversation",
            business_slug=business.slug,
            kind=kind,
        )
        return False

    try:
        await enqueue_outbound(
            session,
            business_slug=business.slug,
            wa_id=appointment.customer_wa_id,
            message=message,
            dedupe_key=dedupe_key,
        )
    except WindowClosedError:
        logger.warning(
            "reminder_window_closed",
            business_slug=business.slug,
            kind=kind,
            appointment_id=appointment.id,
        )
        return False
    return True
