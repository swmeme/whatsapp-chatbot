"""LGPD operations: export, deletion and retention."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any, cast

import structlog
from sqlalchemy import CursorResult, and_, delete, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.db.models import Appointment, Conversation, Job, Message, WebhookEvent
from app.db.queue import enqueue
from app.domain.business import BusinessConfig
from app.domain.calendar import CalendarGateway
from app.services.appointments import (
    CALENDAR_CLEANUP_JOB,
    CONFIRMED,
    cancel_appointment,
)
from app.services.conversations import as_utc, get_conversation
from app.services.outbox import OUTBOUND_MESSAGE_JOB
from app.services.webhook_ingest import INBOUND_MESSAGE_JOB

logger = structlog.get_logger(__name__)

DELETE_COMMANDS = {
    "apagar meus dados",
    "excluir meus dados",
    "quero apagar meus dados",
    "quero excluir meus dados",
    "/lgpd apagar",
    "/lgpd excluir",
}
EXPORT_COMMANDS = {
    "exportar meus dados",
    "quero exportar meus dados",
    "/lgpd exportar",
}


def lgpd_command(text: str) -> str | None:
    normalized = " ".join(text.strip().lower().split())
    if normalized in DELETE_COMMANDS:
        return "delete"
    if normalized in EXPORT_COMMANDS:
        return "export"
    return None


async def export_customer_data(
    session: AsyncSession,
    *,
    business_slug: str,
    wa_id: str,
    now: datetime | None = None,
) -> dict[str, Any]:
    conversation = await get_conversation(session, business_slug=business_slug, wa_id=wa_id)
    messages: list[dict[str, Any]] = []
    conversation_data: dict[str, Any] | None = None

    if conversation is not None:
        conversation_data = {
            "id": conversation.id,
            "state": conversation.state,
            "customer_name": conversation.customer_name,
            "summary": conversation.summary,
            "last_inbound_at": _iso(conversation.last_inbound_at),
        }
        rows = await session.scalars(
            select(Message)
            .where(Message.conversation_id == conversation.id)
            .order_by(Message.created_at, Message.id)
        )
        messages = [
            {
                "direction": row.direction,
                "content": row.content,
                "created_at": _iso(row.created_at),
            }
            for row in rows
        ]

    appointment_rows = await session.scalars(
        select(Appointment)
        .where(
            Appointment.business_slug == business_slug,
            Appointment.customer_wa_id == wa_id,
        )
        .order_by(Appointment.starts_at)
    )
    appointments = [
        {
            "id": row.id,
            "service_id": row.service_id,
            "professional_id": row.professional_id,
            "starts_at": _iso(row.starts_at),
            "ends_at": _iso(row.ends_at),
            "status": row.status,
        }
        for row in appointment_rows
    ]

    return {
        "business_slug": business_slug,
        "wa_id": wa_id,
        "exported_at": (now or datetime.now(UTC)).isoformat(),
        "conversation": conversation_data,
        "messages": messages,
        "appointments": appointments,
    }


async def delete_customer_data(
    session: AsyncSession,
    business: BusinessConfig,
    calendar: CalendarGateway | None,
    wa_id: str,
    *,
    exclude_job_id: int | None = None,
    now: datetime | None = None,
) -> dict[str, int]:
    current_time = now or datetime.now(UTC)
    conversation = await get_conversation(
        session,
        business_slug=business.slug,
        wa_id=wa_id,
    )

    cancelled = 0
    calendar_cleanup = 0
    appointments = list(
        await session.scalars(
            select(Appointment).where(
                Appointment.business_slug == business.slug,
                Appointment.customer_wa_id == wa_id,
                Appointment.status == CONFIRMED,
                Appointment.ends_at >= current_time,
            )
        )
    )
    for appointment in appointments:
        try:
            await cancel_appointment(
                session,
                calendar,
                business,
                appointment_id=appointment.id,
            )
            cancelled += 1
        except Exception:
            event_id = appointment.calendar_event_id
            if event_id and business.google_calendar_id:
                await enqueue(
                    session,
                    dedupe_key=f"calendar-cleanup:{event_id}",
                    business_slug=business.slug,
                    kind=CALENDAR_CLEANUP_JOB,
                    payload={
                        "calendar_id": business.google_calendar_id,
                        "event_id": event_id,
                    },
                )
                calendar_cleanup += 1
            logger.warning(
                "lgpd_appointment_cancel_failed",
                business_slug=business.slug,
                appointment_id=appointment.id,
                cleanup_queued=bool(event_id),
            )

    message_count = 0
    if conversation is not None:
        message_count = await _delete(
            session,
            delete(Message).where(Message.conversation_id == conversation.id),
        )
        await _delete(
            session,
            delete(Conversation).where(Conversation.id == conversation.id),
        )

    appointment_count = await _delete(
        session,
        delete(Appointment).where(
            Appointment.business_slug == business.slug,
            Appointment.customer_wa_id == wa_id,
        ),
    )
    event_count = await _delete(
        session,
        delete(WebhookEvent).where(
            WebhookEvent.business_slug == business.slug,
            or_(
                WebhookEvent.payload["from"].as_string() == wa_id,
                WebhookEvent.payload["recipient_id"].as_string() == wa_id,
            ),
        ),
    )

    job_conditions = [Job.business_slug == business.slug]
    if exclude_job_id is not None:
        job_conditions.append(Job.id != exclude_job_id)
    job_count = await _delete(
        session,
        delete(Job).where(
            *job_conditions,
            or_(
                and_(
                    Job.kind == INBOUND_MESSAGE_JOB,
                    Job.payload["message"]["from"].as_string() == wa_id,
                ),
                and_(
                    Job.kind == OUTBOUND_MESSAGE_JOB,
                    Job.payload["wa_id"].as_string() == wa_id,
                ),
            ),
        ),
    )

    await session.flush()
    logger.info(
        "lgpd_delete_completed",
        business_slug=business.slug,
        messages=message_count,
        appointments=appointment_count,
        events=event_count,
        jobs=job_count,
        cancelled=cancelled,
        calendar_cleanup=calendar_cleanup,
    )
    return {
        "messages": message_count,
        "appointments": appointment_count,
        "events": event_count,
        "jobs": job_count,
        "cancelled": cancelled,
        "calendar_cleanup": calendar_cleanup,
    }


async def purge_expired_data(
    session: AsyncSession,
    settings: Settings,
    *,
    retention_days: int | None = None,
    now: datetime | None = None,
) -> dict[str, int]:
    days = retention_days or settings.data_retention_days
    cutoff = (now or datetime.now(UTC)) - timedelta(days=days)

    messages = await _delete(
        session,
        delete(Message).where(Message.created_at < cutoff),
    )
    events = await _delete(
        session,
        delete(WebhookEvent).where(WebhookEvent.received_at < cutoff),
    )
    conversations = await _delete(
        session,
        delete(Conversation).where(
            Conversation.last_inbound_at.is_not(None),
            Conversation.last_inbound_at < cutoff,
            ~select(Message.id).where(Message.conversation_id == Conversation.id).exists(),
        ),
    )
    await session.flush()
    logger.info(
        "lgpd_retention_completed",
        messages=messages,
        events=events,
        conversations=conversations,
        retention_days=days,
    )
    return {
        "messages": messages,
        "events": events,
        "conversations": conversations,
    }


async def _delete(session: AsyncSession, statement: Any) -> int:
    result = await session.execute(statement)
    return int(cast(CursorResult[Any], result).rowcount or 0)


def _iso(value: datetime | None) -> str | None:
    return as_utc(value).isoformat() if value is not None else None
