"""Conversation message persistence and history loading."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Conversation, Message


async def record_inbound(
    session: AsyncSession,
    *,
    business_slug: str,
    conversation_id: int,
    wa_message_id: str,
    content: str,
) -> Message | None:
    """Store an inbound text exactly once. Returns None for a duplicate."""

    existing = await session.scalar(
        select(Message.id).where(
            Message.business_slug == business_slug,
            Message.wa_message_id == wa_message_id,
        )
    )
    if existing is not None:
        return None

    message = Message(
        business_slug=business_slug,
        conversation_id=conversation_id,
        wa_message_id=wa_message_id,
        direction="inbound",
        role="user",
        content=content,
    )
    try:
        async with session.begin_nested():
            session.add(message)
            await session.flush()
    except IntegrityError:
        return None
    return message


async def record_outbound(
    session: AsyncSession,
    *,
    business_slug: str,
    wa_id: str,
    wa_message_id: str | None,
    content: str,
) -> Message | None:
    """Store an outbound text when there is a customer conversation."""

    conversation = await session.scalar(
        select(Conversation).where(
            Conversation.business_slug == business_slug,
            Conversation.wa_id == wa_id,
        )
    )
    if conversation is None:
        return None

    message = Message(
        business_slug=business_slug,
        conversation_id=conversation.id,
        wa_message_id=wa_message_id,
        direction="outbound",
        role="assistant",
        content=content,
    )
    if wa_message_id is not None:
        existing = await session.scalar(
            select(Message.id).where(
                Message.business_slug == business_slug,
                Message.wa_message_id == wa_message_id,
            )
        )
        if existing is not None:
            return None

    try:
        async with session.begin_nested():
            session.add(message)
            await session.flush()
    except IntegrityError:
        return None
    return message


async def load_history(
    session: AsyncSession,
    *,
    business_slug: str,
    conversation_id: int,
    limit: int = 20,
) -> list[Message]:
    statement = (
        select(Message)
        .where(
            Message.business_slug == business_slug,
            Message.conversation_id == conversation_id,
            Message.role.in_(("user", "assistant")),
            Message.content != "",
        )
        .order_by(Message.created_at.desc(), Message.id.desc())
        .limit(limit)
    )
    rows = await session.scalars(statement)
    return list(reversed(list(rows)))
