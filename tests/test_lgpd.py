from __future__ import annotations

from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from tests.fakes import FakeCalendar

from app.core.config import Settings
from app.db.models import Appointment, Conversation, Job, Message, WebhookEvent
from app.domain.business import BusinessConfig
from app.services.conversations import touch_inbound
from app.services.lgpd import (
    delete_customer_data,
    export_customer_data,
    lgpd_command,
    purge_expired_data,
)
from app.services.messages import record_inbound

TZ = ZoneInfo("America/Sao_Paulo")
NOW = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)
WA_ID = "5511999999999"


async def _seed(
    factory: async_sessionmaker[AsyncSession],
    business: BusinessConfig,
) -> int:
    start = datetime.combine(datetime(2026, 12, 1).date(), time(9, 0), tzinfo=TZ)
    async with factory() as session:
        conversation = await touch_inbound(
            session,
            business_slug=business.slug,
            wa_id=WA_ID,
            occurred_at=NOW,
            customer_name="Ana",
        )
        await record_inbound(
            session,
            business_slug=business.slug,
            conversation_id=conversation.id,
            wa_message_id="wamid.1",
            content="Olá",
        )
        session.add(
            Appointment(
                id="appt-1",
                business_slug=business.slug,
                professional_id="joao",
                service_id="corte-masculino",
                customer_wa_id=WA_ID,
                customer_name="Ana",
                starts_at=start.astimezone(UTC),
                ends_at=(start + timedelta(minutes=30)).astimezone(UTC),
                status="confirmed",
                calendar_sync_status="not_configured",
            )
        )
        session.add(
            WebhookEvent(
                event_key="message:wamid.1",
                event_type="message",
                business_slug=business.slug,
                wa_message_id="wamid.1",
                outcome="queued",
                payload={"from": WA_ID},
            )
        )
        session.add(
            Job(
                dedupe_key="job:message:wamid.1",
                business_slug=business.slug,
                kind="inbound_message",
                payload={"message": {"from": WA_ID}},
                status="pending",
            )
        )
        await session.commit()
        return conversation.id


async def test_command_detection() -> None:
    assert lgpd_command("  Apagar   meus dados ") == "delete"
    assert lgpd_command("/lgpd excluir") == "delete"
    assert lgpd_command("EXPORTAR MEUS DADOS") == "export"
    assert lgpd_command("quero marcar um horário") is None


async def test_export_returns_customer_data(
    session_factory: async_sessionmaker[AsyncSession],
    business: BusinessConfig,
) -> None:
    await _seed(session_factory, business)

    async with session_factory() as session:
        data = await export_customer_data(
            session,
            business_slug=business.slug,
            wa_id=WA_ID,
            now=NOW,
        )

    assert data["wa_id"] == WA_ID
    assert data["conversation"]["customer_name"] == "Ana"
    assert len(data["messages"]) == 1
    assert data["messages"][0]["content"] == "Olá"
    assert len(data["appointments"]) == 1


async def test_delete_removes_personal_data(
    session_factory: async_sessionmaker[AsyncSession],
    business: BusinessConfig,
) -> None:
    await _seed(session_factory, business)

    async with session_factory() as session:
        result = await delete_customer_data(
            session,
            business,
            FakeCalendar(),
            WA_ID,
            now=NOW,
        )
        await session.commit()

    assert result["messages"] == 1
    assert result["appointments"] == 1
    assert result["events"] == 1
    assert result["jobs"] == 1

    async with session_factory() as session:
        for model in (Message, Conversation, Appointment, Job, WebhookEvent):
            count = await session.scalar(select(func.count()).select_from(model))
            assert count == 0, model.__name__


async def test_delete_queues_calendar_cleanup_when_google_fails(
    session_factory: async_sessionmaker[AsyncSession],
    business: BusinessConfig,
) -> None:
    await _seed(session_factory, business)
    async with session_factory() as session:
        appointment = await session.scalar(select(Appointment))
        assert appointment is not None
        appointment.calendar_event_id = "evt-1"
        await session.commit()

    calendar = FakeCalendar(fail_delete=True)
    async with session_factory() as session:
        result = await delete_customer_data(
            session,
            business,
            calendar,
            WA_ID,
            now=NOW,
        )
        await session.commit()

    assert result["calendar_cleanup"] == 1
    async with session_factory() as session:
        jobs = list(await session.scalars(select(Job)))
    assert any(job.kind == "calendar_cleanup" for job in jobs)


async def test_purge_removes_old_data(
    session_factory: async_sessionmaker[AsyncSession],
    business: BusinessConfig,
) -> None:
    old = NOW - timedelta(days=400)
    async with session_factory() as session:
        conversation = Conversation(
            business_slug=business.slug,
            wa_id=WA_ID,
            state="bot",
            last_inbound_at=old,
        )
        session.add(conversation)
        await session.flush()
        session.add(
            Message(
                business_slug=business.slug,
                conversation_id=conversation.id,
                wa_message_id="wamid.old",
                direction="inbound",
                role="user",
                content="antiga",
                created_at=old,
            )
        )
        session.add(
            WebhookEvent(
                event_key="message:old",
                event_type="message",
                business_slug=business.slug,
                wa_message_id="wamid.old",
                outcome="queued",
                payload={},
                received_at=old,
            )
        )
        await session.commit()

    settings = Settings(_env_file=None, app_env="test", data_retention_days=30)
    async with session_factory() as session:
        result = await purge_expired_data(
            session,
            settings,
            now=NOW,
        )
        await session.commit()

    assert result == {"messages": 1, "events": 1, "conversations": 1}
    async with session_factory() as session:
        for model in (Message, WebhookEvent, Conversation):
            count = await session.scalar(select(func.count()).select_from(model))
            assert count == 0, model.__name__
