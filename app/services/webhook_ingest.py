"""Turn a validated webhook payload into idempotent events and queue jobs."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import structlog
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.db.models import WebhookEvent
from app.db.queue import enqueue
from app.domain.whatsapp import (
    Contact,
    InboundMessage,
    MessageStatus,
    WhatsAppWebhook,
    parse_timestamp,
)
from app.services.antispam import is_rate_limited
from app.services.business_config import BusinessRegistry
from app.services.conversations import touch_inbound
from app.services.messages import record_inbound

logger = structlog.get_logger(__name__)

INBOUND_MESSAGE_JOB = "inbound_message"


@dataclass
class IngestResult:
    accepted: int = 0
    duplicates: int = 0
    queued: int = 0
    unrouted: int = 0
    rate_limited: int = 0


async def _store_event(session: AsyncSession, event: WebhookEvent) -> bool:
    """Insert an event, returning False when its idempotency key already exists."""

    try:
        async with session.begin_nested():
            session.add(event)
            await session.flush()
    except IntegrityError:
        return False
    return True


def _event_payload(message: InboundMessage | MessageStatus) -> dict[str, Any]:
    payload: dict[str, Any] = message.model_dump(mode="json", by_alias=True)
    return payload


async def ingest_webhook(
    session: AsyncSession,
    registry: BusinessRegistry,
    payload: WhatsAppWebhook,
    settings: Settings,
) -> IngestResult:
    businesses = registry.load_all()
    by_phone = {config.phone_number_id: config for config in businesses.values()}
    result = IngestResult()

    for entry in payload.entry:
        for change in entry.changes:
            phone_number_id = change.value.metadata.phone_number_id
            business = by_phone.get(phone_number_id)
            business_slug = business.slug if business else None

            for message in change.value.messages:
                event_key = f"message:{message.id}"
                if business is None:
                    event = WebhookEvent(
                        event_key=event_key,
                        event_type="message",
                        business_slug=None,
                        wa_message_id=message.id,
                        outcome="unrouted",
                        payload=_event_payload(message),
                    )
                    if not await _store_event(session, event):
                        result.duplicates += 1
                        continue
                    result.accepted += 1
                    result.unrouted += 1
                    logger.warning(
                        "webhook_unknown_phone_number_id",
                        phone_number_id=phone_number_id,
                        event_key=event_key,
                    )
                    continue

                conversation = await touch_inbound(
                    session,
                    business_slug=business.slug,
                    wa_id=message.from_,
                    occurred_at=parse_timestamp(message.timestamp),
                    customer_name=_contact_name(change.value.contacts, message.from_),
                )
                limited = await is_rate_limited(
                    session,
                    conversation_id=conversation.id,
                    settings=settings,
                )
                event = WebhookEvent(
                    event_key=event_key,
                    event_type="message",
                    business_slug=business_slug,
                    wa_message_id=message.id,
                    outcome="rate_limited" if limited else "queued",
                    payload=_event_payload(message),
                )
                if not await _store_event(session, event):
                    result.duplicates += 1
                    continue

                result.accepted += 1
                if limited:
                    result.rate_limited += 1
                    logger.warning(
                        "webhook_rate_limited",
                        business_slug=business.slug,
                        event_key=event_key,
                    )
                else:
                    job = await enqueue(
                        session,
                        dedupe_key=f"job:{event_key}",
                        business_slug=business.slug,
                        kind=INBOUND_MESSAGE_JOB,
                        payload={"message": _event_payload(message)},
                    )
                    if job is not None:
                        result.queued += 1

                await record_inbound(
                    session,
                    business_slug=business.slug,
                    conversation_id=conversation.id,
                    wa_message_id=message.id,
                    content=_message_content(message),
                )

            for status in change.value.statuses:
                event_key = f"status:{status.id}:{status.status}:{status.timestamp}"
                event = WebhookEvent(
                    event_key=event_key,
                    event_type="status",
                    business_slug=business_slug,
                    wa_message_id=status.id,
                    outcome="ignored" if business else "unrouted",
                    payload=_event_payload(status),
                )
                if not await _store_event(session, event):
                    result.duplicates += 1
                    continue

                result.accepted += 1
                if business is None:
                    result.unrouted += 1
                    logger.warning(
                        "webhook_unknown_phone_number_id",
                        phone_number_id=phone_number_id,
                        event_key=event_key,
                    )

    await session.commit()
    logger.info(
        "webhook_ingested",
        accepted=result.accepted,
        duplicates=result.duplicates,
        queued=result.queued,
        unrouted=result.unrouted,
        rate_limited=result.rate_limited,
    )
    return result


def _contact_name(contacts: list[Contact], wa_id: str) -> str | None:
    for contact in contacts:
        if contact.wa_id == wa_id and contact.profile and contact.profile.name:
            return contact.profile.name.strip() or None
    return None


def _message_content(message: InboundMessage) -> str:
    if message.type == "text" and message.text is not None:
        body = message.text.body.strip()
        if body:
            return body
    return f"[mensagem do tipo {message.type} recebida; conteúdo não suportado]"
