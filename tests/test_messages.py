from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.models import Message
from app.services.conversations import touch_inbound
from app.services.messages import load_history, record_inbound, record_outbound

BUSINESS = "barbearia-do-joao"
WA_ID = "5511999999999"


async def _conversation_id(factory: async_sessionmaker[AsyncSession]) -> int:
    async with factory() as session:
        conversation = await touch_inbound(
            session,
            business_slug=BUSINESS,
            wa_id=WA_ID,
            occurred_at=datetime.now(UTC),
            customer_name="Ana",
        )
        await session.commit()
        return conversation.id


async def test_inbound_is_idempotent(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    conversation_id = await _conversation_id(session_factory)

    async with session_factory() as session:
        first = await record_inbound(
            session,
            business_slug=BUSINESS,
            conversation_id=conversation_id,
            wa_message_id="wamid.1",
            content="Olá",
        )
        second = await record_inbound(
            session,
            business_slug=BUSINESS,
            conversation_id=conversation_id,
            wa_message_id="wamid.1",
            content="Olá",
        )
        await session.commit()

    assert first is not None
    assert second is None

    async with session_factory() as session:
        total = await session.scalar(select(func.count()).select_from(Message))
    assert total == 1


async def test_history_returns_last_messages_in_order(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    conversation_id = await _conversation_id(session_factory)
    base = datetime.now(UTC)

    async with session_factory() as session:
        for index in range(25):
            session.add(
                Message(
                    business_slug=BUSINESS,
                    conversation_id=conversation_id,
                    wa_message_id=f"wamid.{index}",
                    direction="inbound" if index % 2 == 0 else "outbound",
                    role="user" if index % 2 == 0 else "assistant",
                    content=f"mensagem {index}",
                    created_at=base + timedelta(seconds=index),
                )
            )
        await session.commit()

    async with session_factory() as session:
        history = await load_history(
            session,
            business_slug=BUSINESS,
            conversation_id=conversation_id,
            limit=10,
        )

    assert len(history) == 10
    assert [item.content for item in history] == [f"mensagem {index}" for index in range(15, 25)]


async def test_outbound_requires_existing_conversation(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    conversation_id = await _conversation_id(session_factory)

    async with session_factory() as session:
        stored = await record_outbound(
            session,
            business_slug=BUSINESS,
            wa_id=WA_ID,
            wa_message_id="wamid.out.1",
            content="Resposta",
        )
        await session.commit()

    assert stored is not None
    assert stored.conversation_id == conversation_id
    assert stored.direction == "outbound"

    async with session_factory() as session:
        missing = await record_outbound(
            session,
            business_slug=BUSINESS,
            wa_id="5511777777777",
            wa_message_id="wamid.out.2",
            content="Resposta",
        )
    assert missing is None
