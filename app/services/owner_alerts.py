"""Owner operational alerts and per-business preferences."""

from __future__ import annotations

from datetime import UTC, datetime

import structlog
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Conversation, OwnerAlertLog, OwnerAlertPreference
from app.domain.business import BusinessConfig
from app.services.outbox import TextOutbound, WindowClosedError, enqueue_outbound

logger = structlog.get_logger(__name__)

EVENT_TYPES = (
    "new_booking",
    "reschedule",
    "cancellation",
    "late",
    "handoff",
    "payment_confirmed",
    "payment_failed",
)
DEFAULT_PREFERENCES = {
    "new_booking": True,
    "reschedule": True,
    "cancellation": True,
    "late": True,
    "handoff": True,
    "payment_confirmed": False,
    "payment_failed": False,
}


async def preference_enabled(
    session: AsyncSession,
    *,
    business_slug: str,
    event_type: str,
) -> bool:
    preference = await session.scalar(
        select(OwnerAlertPreference).where(
            OwnerAlertPreference.business_slug == business_slug,
            OwnerAlertPreference.event_type == event_type,
        )
    )
    if preference is None:
        return DEFAULT_PREFERENCES.get(event_type, False)
    return preference.enabled


async def set_preference(
    session: AsyncSession,
    *,
    business_slug: str,
    event_type: str,
    enabled: bool,
) -> None:
    if event_type not in EVENT_TYPES:
        raise ValueError(f"unknown owner alert event: {event_type}")
    preference = await session.scalar(
        select(OwnerAlertPreference).where(
            OwnerAlertPreference.business_slug == business_slug,
            OwnerAlertPreference.event_type == event_type,
        )
    )
    if preference is None:
        session.add(
            OwnerAlertPreference(
                business_slug=business_slug,
                event_type=event_type,
                enabled=enabled,
            )
        )
    else:
        preference.enabled = enabled
    await session.flush()


async def notify_owner(
    session: AsyncSession,
    business: BusinessConfig,
    conversation: Conversation | None,
    *,
    event_type: str,
    dedupe_key: str,
    text: str,
    appointment_id: str | None = None,
) -> bool:
    """Queue a deduplicated owner alert when the owner enabled that event."""

    if event_type not in EVENT_TYPES:
        raise ValueError(f"unknown owner alert event: {event_type}")
    if not await preference_enabled(
        session,
        business_slug=business.slug,
        event_type=event_type,
    ):
        return False

    existing = await session.scalar(
        select(OwnerAlertLog.id).where(OwnerAlertLog.dedupe_key == dedupe_key)
    )
    if existing is not None:
        return False

    log = OwnerAlertLog(
        business_slug=business.slug,
        conversation_id=conversation.id if conversation else None,
        appointment_id=appointment_id,
        event_type=event_type,
        dedupe_key=dedupe_key,
        status="queued",
    )
    try:
        async with session.begin_nested():
            session.add(log)
            await session.flush()
    except IntegrityError:
        return False

    try:
        await enqueue_outbound(
            session,
            business_slug=business.slug,
            wa_id=business.owner_wa_id,
            message=TextOutbound(body=text[:4096]),
            dedupe_key=f"owner-alert:{dedupe_key}",
        )
    except WindowClosedError:
        log.status = "window_closed"
        logger.warning(
            "owner_alert_window_closed",
            business_slug=business.slug,
            event_type=event_type,
        )
        return False
    except Exception:
        log.status = "failed"
        logger.exception(
            "owner_alert_failed",
            business_slug=business.slug,
            event_type=event_type,
        )
        return False

    await session.flush()
    logger.info(
        "owner_alert_queued",
        business_slug=business.slug,
        event_type=event_type,
        at=datetime.now(UTC).isoformat(),
    )
    return True
