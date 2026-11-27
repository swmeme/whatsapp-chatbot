"""Conversation state and the 24-hour WhatsApp customer service window."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Conversation

BOT_STATE = "bot"
HUMAN_STATE = "human"
CLOSED_STATE = "closed"


def as_utc(value: datetime) -> datetime:
    """SQLite returns naive datetimes; treat them as UTC."""

    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def window_is_open(
    last_inbound_at: datetime | None,
    *,
    now: datetime,
    hours: int = 24,
) -> bool:
    if last_inbound_at is None:
        return False
    return now - as_utc(last_inbound_at) < timedelta(hours=hours)


async def get_conversation(
    session: AsyncSession,
    *,
    business_slug: str,
    wa_id: str,
) -> Conversation | None:
    return await session.scalar(
        select(Conversation).where(
            Conversation.business_slug == business_slug,
            Conversation.wa_id == wa_id,
        )
    )


async def touch_inbound(
    session: AsyncSession,
    *,
    business_slug: str,
    wa_id: str,
    occurred_at: datetime,
    customer_name: str | None = None,
) -> Conversation:
    """Create or update the conversation, never moving the window backwards."""

    conversation = await get_conversation(session, business_slug=business_slug, wa_id=wa_id)
    if conversation is not None:
        if conversation.last_inbound_at is None or occurred_at > as_utc(
            conversation.last_inbound_at
        ):
            conversation.last_inbound_at = occurred_at
        if customer_name and not conversation.customer_name:
            conversation.customer_name = customer_name
        return conversation

    conversation = Conversation(
        business_slug=business_slug,
        wa_id=wa_id,
        customer_name=customer_name,
        state=BOT_STATE,
        last_inbound_at=occurred_at,
    )
    try:
        async with session.begin_nested():
            session.add(conversation)
            await session.flush()
    except IntegrityError:
        # Another delivery created the same conversation concurrently.
        existing = await get_conversation(session, business_slug=business_slug, wa_id=wa_id)
        if existing is None:
            raise
        if existing.last_inbound_at is None or occurred_at > as_utc(existing.last_inbound_at):
            existing.last_inbound_at = occurred_at
        return existing
    return conversation


async def set_state(
    session: AsyncSession,
    *,
    business_slug: str,
    wa_id: str,
    state: str,
) -> Conversation:
    conversation = await get_conversation(session, business_slug=business_slug, wa_id=wa_id)
    if conversation is None:
        conversation = Conversation(
            business_slug=business_slug,
            wa_id=wa_id,
            state=state,
        )
        session.add(conversation)
    else:
        conversation.state = state
    await session.flush()
    return conversation
