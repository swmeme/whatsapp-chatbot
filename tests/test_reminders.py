from __future__ import annotations

import shutil
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.models import Appointment, Job
from app.services.business_config import BusinessRegistry
from app.services.conversations import touch_inbound
from app.services.reminders import send_due_reminders

TZ = ZoneInfo("America/Sao_Paulo")
WA_ID = "5511999999999"
EXAMPLE_PATH = Path(__file__).parents[1] / "examples" / "barbearia.yaml"


async def _setup(
    factory: async_sessionmaker[AsyncSession],
    *,
    starts_at: datetime,
    with_conversation: bool = True,
) -> str:
    async with factory() as session:
        if with_conversation:
            await touch_inbound(
                session,
                business_slug="barbearia-do-joao",
                wa_id=WA_ID,
                occurred_at=datetime.now(UTC),
                customer_name="Ana",
            )
        appointment = Appointment(
            id=f"appt-{starts_at.timestamp()}",
            business_slug="barbearia-do-joao",
            professional_id="joao",
            service_id="corte-masculino",
            customer_wa_id=WA_ID,
            customer_name="Ana",
            starts_at=starts_at.astimezone(UTC),
            ends_at=(starts_at + timedelta(minutes=30)).astimezone(UTC),
            status="confirmed",
            calendar_sync_status="not_configured",
        )
        session.add(appointment)
        await session.commit()
        return appointment.id


def _registry(tmp_path: Path) -> BusinessRegistry:
    config_dir = tmp_path / "businesses"
    config_dir.mkdir(exist_ok=True)
    shutil.copy(EXAMPLE_PATH, config_dir / "barbearia.yaml")
    return BusinessRegistry(config_dir)


async def test_day_before_reminder_is_queued_once(
    session_factory: async_sessionmaker[AsyncSession],
    tmp_path: Path,
) -> None:
    now = datetime.combine(date(2026, 12, 1), time(12, 0), tzinfo=TZ)
    tomorrow = datetime.combine(date(2026, 12, 2), time(9, 0), tzinfo=TZ)
    appointment_id = await _setup(session_factory, starts_at=tomorrow)

    async with session_factory() as session:
        result = await send_due_reminders(session, _registry(tmp_path), now=now)
        await session.commit()

    assert result.day_before == 1

    async with session_factory() as session:
        appointment = await session.get(Appointment, appointment_id)
        jobs = list(await session.scalars(select(Job)))
    assert appointment is not None
    assert appointment.reminder_day_before_sent_at is not None
    assert len(jobs) == 1
    assert "amanhã" in jobs[0].payload["message"]["body"]

    async with session_factory() as session:
        second = await send_due_reminders(session, _registry(tmp_path), now=now)
        await session.commit()
        count = await session.scalar(select(func.count()).select_from(Job))
    assert second.day_before == 0
    assert count == 1


async def test_thirty_minute_reminder_is_queued(
    session_factory: async_sessionmaker[AsyncSession],
    tmp_path: Path,
) -> None:
    now = datetime.combine(date(2026, 12, 1), time(14, 0), tzinfo=TZ)
    start = now + timedelta(minutes=20)
    appointment_id = await _setup(session_factory, starts_at=start)

    async with session_factory() as session:
        result = await send_due_reminders(session, _registry(tmp_path), now=now)
        await session.commit()

    assert result.thirty_minutes == 1

    async with session_factory() as session:
        appointment = await session.get(Appointment, appointment_id)
        job = await session.scalar(select(Job))
    assert appointment is not None
    assert appointment.reminder_30m_sent_at is not None
    assert job is not None
    assert "30 minutos" in job.payload["message"]["body"]


async def test_reminder_without_window_is_marked(
    session_factory: async_sessionmaker[AsyncSession],
    tmp_path: Path,
) -> None:
    now = datetime.combine(date(2026, 12, 1), time(12, 0), tzinfo=TZ)
    tomorrow = datetime.combine(date(2026, 12, 2), time(9, 0), tzinfo=TZ)
    appointment_id = await _setup(
        session_factory,
        starts_at=tomorrow,
        with_conversation=False,
    )

    async with session_factory() as session:
        result = await send_due_reminders(session, _registry(tmp_path), now=now)
        await session.commit()

    assert result.window_closed == 1

    async with session_factory() as session:
        appointment = await session.get(Appointment, appointment_id)
        jobs = list(await session.scalars(select(Job)))
    assert appointment is not None
    assert appointment.reminder_day_before_sent_at is not None
    assert jobs == []
