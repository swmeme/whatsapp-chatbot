from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from tests.fakes import FakeLLM

from app.agent.llm import LLMResponse
from app.core.config import Settings
from app.db.models import Conversation, Message
from app.domain.business import BusinessConfig
from app.services.conversations import touch_inbound
from app.services.summary import maybe_update_summary

BUSINESS = "barbearia-do-joao"
WA_ID = "5511999999999"
NOW = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)


async def _conversation(
    factory: async_sessionmaker[AsyncSession],
    business: BusinessConfig,
) -> Conversation:
    async with factory() as session:
        conversation = await touch_inbound(
            session,
            business_slug=business.slug,
            wa_id=WA_ID,
            occurred_at=NOW,
        )
        await session.commit()
        return conversation


async def _add_messages(
    factory: async_sessionmaker[AsyncSession],
    conversation_id: int,
    count: int,
) -> None:
    async with factory() as session:
        for index in range(count):
            session.add(
                Message(
                    business_slug=BUSINESS,
                    conversation_id=conversation_id,
                    wa_message_id=f"wamid.summary.{index}",
                    direction="inbound" if index % 2 == 0 else "outbound",
                    role="user" if index % 2 == 0 else "assistant",
                    content=f"mensagem {index}",
                    created_at=NOW,
                )
            )
        await session.commit()


def _settings(min_messages: int = 2) -> Settings:
    return Settings(
        _env_file=None,
        app_env="test",
        summary_min_messages=min_messages,
        summary_window_messages=10,
    )


async def test_summary_is_generated_above_threshold(
    session_factory: async_sessionmaker[AsyncSession],
    business: BusinessConfig,
) -> None:
    conversation = await _conversation(session_factory, business)
    await _add_messages(session_factory, conversation.id, 3)
    llm = FakeLLM([LLMResponse(content="Cliente quer corte; sem agendamento.", tool_calls=())])

    async with session_factory() as session:
        current = await session.get(Conversation, conversation.id)
        assert current is not None
        await maybe_update_summary(
            session,
            llm,
            _settings(),
            business,
            current,
            NOW,
        )
        await session.commit()

    assert len(llm.calls) == 1
    async with session_factory() as session:
        stored = await session.get(Conversation, conversation.id)
    assert stored is not None
    assert stored.summary == "Cliente quer corte; sem agendamento."
    assert stored.summary_updated_at is not None


async def test_summary_is_skipped_below_threshold(
    session_factory: async_sessionmaker[AsyncSession],
    business: BusinessConfig,
) -> None:
    conversation = await _conversation(session_factory, business)
    await _add_messages(session_factory, conversation.id, 1)
    llm = FakeLLM([])

    async with session_factory() as session:
        current = await session.get(Conversation, conversation.id)
        assert current is not None
        await maybe_update_summary(
            session,
            llm,
            _settings(min_messages=2),
            business,
            current,
            NOW,
        )

    assert llm.calls == []


async def test_summary_ignores_empty_response(
    session_factory: async_sessionmaker[AsyncSession],
    business: BusinessConfig,
) -> None:
    conversation = await _conversation(session_factory, business)
    await _add_messages(session_factory, conversation.id, 2)
    llm = FakeLLM([LLMResponse(content=None, tool_calls=())])

    async with session_factory() as session:
        current = await session.get(Conversation, conversation.id)
        assert current is not None
        await maybe_update_summary(
            session,
            llm,
            _settings(),
            business,
            current,
            NOW,
        )

    async with session_factory() as session:
        stored = await session.scalar(select(Conversation))
    assert stored is not None
    assert stored.summary is None
