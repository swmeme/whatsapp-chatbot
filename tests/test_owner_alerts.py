from __future__ import annotations

from datetime import UTC, datetime

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.models import Job, OwnerAlertLog
from app.domain.business import BusinessConfig
from app.services.conversations import touch_inbound
from app.services.owner_alerts import (
    notify_owner,
    preference_enabled,
    set_preference,
)

WA_ID = "5511999999999"


async def _conversation(
    factory: async_sessionmaker[AsyncSession],
    business: BusinessConfig,
    wa_id: str,
):
    async with factory() as session:
        conversation = await touch_inbound(
            session,
            business_slug=business.slug,
            wa_id=wa_id,
            occurred_at=datetime.now(UTC),
        )
        await session.commit()
        return conversation


async def test_default_preferences_and_override(
    session_factory: async_sessionmaker[AsyncSession],
    business: BusinessConfig,
) -> None:
    async with session_factory() as session:
        assert await preference_enabled(
            session,
            business_slug=business.slug,
            event_type="handoff",
        )
        assert not await preference_enabled(
            session,
            business_slug=business.slug,
            event_type="payment_failed",
        )

        await set_preference(
            session,
            business_slug=business.slug,
            event_type="late",
            enabled=False,
        )
        await session.commit()

        assert not await preference_enabled(
            session,
            business_slug=business.slug,
            event_type="late",
        )


async def test_set_unknown_preference_is_rejected(
    session_factory: async_sessionmaker[AsyncSession],
    business: BusinessConfig,
) -> None:
    async with session_factory() as session:
        with pytest.raises(ValueError):
            await set_preference(
                session,
                business_slug=business.slug,
                event_type="evento_inexistente",
                enabled=True,
            )


async def test_owner_alert_is_queued_and_deduplicated(
    session_factory: async_sessionmaker[AsyncSession],
    business: BusinessConfig,
) -> None:
    customer = await _conversation(session_factory, business, WA_ID)
    await _conversation(session_factory, business, business.owner_wa_id)

    async with session_factory() as session:
        first = await notify_owner(
            session,
            business,
            customer,
            event_type="new_booking",
            dedupe_key="booking:1",
            text="Novo agendamento para Ana às 9h.",
            appointment_id="appt-1",
        )
        second = await notify_owner(
            session,
            business,
            customer,
            event_type="new_booking",
            dedupe_key="booking:1",
            text="Novo agendamento para Ana às 9h.",
            appointment_id="appt-1",
        )
        await session.commit()

    assert first is True
    assert second is False

    async with session_factory() as session:
        logs = list(await session.scalars(select(OwnerAlertLog)))
        jobs = list(await session.scalars(select(Job).where(Job.kind == "outbound_message")))
    assert len(logs) == 1
    assert logs[0].status == "queued"
    assert len(jobs) == 1
    assert jobs[0].payload["wa_id"] == business.owner_wa_id


async def test_owner_alert_marks_window_closed(
    session_factory: async_sessionmaker[AsyncSession],
    business: BusinessConfig,
) -> None:
    customer = await _conversation(session_factory, business, "5511888888888")

    async with session_factory() as session:
        queued = await notify_owner(
            session,
            business,
            customer,
            event_type="late",
            dedupe_key="late:1",
            text="Cliente vai atrasar 10 minutos.",
        )
        await session.commit()

    assert queued is False

    async with session_factory() as session:
        log = await session.scalar(select(OwnerAlertLog))
    assert log is not None
    assert log.status == "window_closed"
