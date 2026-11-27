from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.models import Conversation, Job
from app.services.conversations import window_is_open
from app.services.outbox import (
    OutboundJobPayload,
    TemplateOutbound,
    TextOutbound,
    WindowClosedError,
    build_graph_payload,
    enqueue_outbound,
)

BUSINESS = "barbearia-do-joao"
WA_ID = "5511999999999"


async def _add_conversation(
    factory: async_sessionmaker[AsyncSession],
    *,
    last_inbound_at: datetime | None,
) -> None:
    async with factory() as session:
        session.add(
            Conversation(
                business_slug=BUSINESS,
                wa_id=WA_ID,
                state="bot",
                last_inbound_at=last_inbound_at,
            )
        )
        await session.commit()


def test_window_is_open_only_within_24_hours() -> None:
    now = datetime.now(UTC)

    assert window_is_open(now - timedelta(hours=1), now=now, hours=24) is True
    assert window_is_open(now - timedelta(hours=25), now=now, hours=24) is False
    assert window_is_open(None, now=now, hours=24) is False


async def test_text_inside_window_is_queued(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await _add_conversation(session_factory, last_inbound_at=datetime.now(UTC))

    async with session_factory() as session:
        job = await enqueue_outbound(
            session,
            business_slug=BUSINESS,
            wa_id=WA_ID,
            message=TextOutbound(body="Olá!"),
            dedupe_key="reply:1",
        )
        await session.commit()

    assert job is not None
    assert job.kind == "outbound_message"
    assert job.dedupe_key == "outbound:reply:1"
    assert job.payload["message"]["type"] == "text"


async def test_text_outside_window_is_rejected(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await _add_conversation(
        session_factory,
        last_inbound_at=datetime.now(UTC) - timedelta(hours=30),
    )

    async with session_factory() as session:
        with pytest.raises(WindowClosedError):
            await enqueue_outbound(
                session,
                business_slug=BUSINESS,
                wa_id=WA_ID,
                message=TextOutbound(body="Olá!"),
                dedupe_key="reply:2",
            )

    async with session_factory() as session:
        assert await session.scalar(select(Job)) is None


async def test_template_is_allowed_outside_window(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with session_factory() as session:
        job = await enqueue_outbound(
            session,
            business_slug=BUSINESS,
            wa_id=WA_ID,
            message=TemplateOutbound(name="lembrete_horario", language="pt_BR"),
            dedupe_key="reminder:1",
        )
        await session.commit()

    assert job is not None
    assert job.payload["message"]["type"] == "template"


async def test_duplicate_outbound_is_not_queued_twice(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await _add_conversation(session_factory, last_inbound_at=datetime.now(UTC))

    async with session_factory() as session:
        first = await enqueue_outbound(
            session,
            business_slug=BUSINESS,
            wa_id=WA_ID,
            message=TextOutbound(body="Olá!"),
            dedupe_key="reply:1",
        )
        second = await enqueue_outbound(
            session,
            business_slug=BUSINESS,
            wa_id=WA_ID,
            message=TextOutbound(body="Olá!"),
            dedupe_key="reply:1",
        )
        await session.commit()

    assert first is not None
    assert second is None


def test_graph_payload_for_text_and_template() -> None:
    text = build_graph_payload(
        OutboundJobPayload(wa_id=WA_ID, message=TextOutbound(body="Oi", preview_url=False))
    )
    assert text["type"] == "text"
    assert text["text"] == {"body": "Oi", "preview_url": False}

    template = build_graph_payload(
        OutboundJobPayload(
            wa_id=WA_ID,
            message=TemplateOutbound(name="alerta", language="pt_BR"),
        )
    )
    assert template["type"] == "template"
    assert template["template"]["name"] == "alerta"
