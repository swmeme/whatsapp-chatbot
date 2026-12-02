from __future__ import annotations

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from tests.fakes import FakeCalendar

from app.agent.tools import ToolContext, execute_tool
from app.db.models import Appointment
from app.domain.business import BusinessConfig
from app.services.conversations import touch_inbound
from app.services.owner_alerts import preference_enabled

TZ = ZoneInfo("America/Sao_Paulo")
NOW = datetime(2026, 11, 30, 6, 0, tzinfo=TZ)
CUSTOMER_WA = "5511888888888"
OWNER_WA = "5511999999999"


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
            customer_name="Ana" if wa_id == CUSTOMER_WA else "Dono",
        )
        await session.commit()
        return conversation


def _payment_business(business: BusinessConfig) -> BusinessConfig:
    return business.model_copy(
        update={
            "payment_mode": "optional",
            "pay_now_discount_percent": 10,
            "pix_key": "pix@teste",
            "payment_link": None,
        }
    )


async def test_booking_with_payment_now_and_owner_confirmation(
    session_factory: async_sessionmaker[AsyncSession],
    business: BusinessConfig,
) -> None:
    configured = _payment_business(business)
    conversation = await _conversation(session_factory, configured, CUSTOMER_WA)
    owner_conversation = await _conversation(session_factory, configured, OWNER_WA)

    async with session_factory() as session:
        customer_context = ToolContext(
            session=session,
            calendar=FakeCalendar(),
            business=configured,
            conversation=conversation,
            wa_id=CUSTOMER_WA,
            now=NOW,
            role="customer",
        )
        result = await execute_tool(
            "book_appointment",
            {
                "service_id": "corte-masculino",
                "professional_id": "joao",
                "start": "2026-12-01T09:00:00-03:00",
                "customer_name": "Ana",
                "payment_choice": "now",
            },
            customer_context,
        )
        await session.commit()

    assert result["status"] == "booked"
    assert result["payment"]["amount_cents"] == 4500
    assert result["payment"]["method"] == "pix"
    assert "pix@teste" in result["payment"]["instructions"]

    async with session_factory() as session:
        appointment = await session.scalar(select(Appointment))
    assert appointment is not None
    assert appointment.payment_status == "pending"
    assert appointment.payment_amount_cents == 4500
    assert appointment.payment_method == "pix"

    async with session_factory() as session:
        owner_context = ToolContext(
            session=session,
            calendar=FakeCalendar(),
            business=configured,
            conversation=owner_conversation,
            wa_id=OWNER_WA,
            now=NOW,
            role="owner",
        )
        confirmed = await execute_tool(
            "confirm_payment",
            {"appointment_id": appointment.id},
            owner_context,
        )
        await session.commit()

    assert confirmed["status"] == "payment_confirmed"

    async with session_factory() as session:
        appointment = await session.get(Appointment, appointment.id)
    assert appointment is not None
    assert appointment.payment_status == "paid"
    assert appointment.payment_confirmed_at is not None


async def test_required_payment_needs_choice(
    session_factory: async_sessionmaker[AsyncSession],
    business: BusinessConfig,
) -> None:
    configured = business.model_copy(update={"payment_mode": "required", "pix_key": "pix@teste"})
    conversation = await _conversation(session_factory, configured, CUSTOMER_WA)

    async with session_factory() as session:
        context = ToolContext(
            session=session,
            calendar=FakeCalendar(),
            business=configured,
            conversation=conversation,
            wa_id=CUSTOMER_WA,
            now=NOW,
            role="customer",
        )
        result = await execute_tool(
            "book_appointment",
            {
                "service_id": "corte-masculino",
                "professional_id": "joao",
                "start": "2026-12-01T09:00:00-03:00",
                "customer_name": "Ana",
            },
            context,
        )
        await session.commit()

    assert result["error"] == "payment_choice_required"

    async with session_factory() as session:
        assert await session.scalar(select(Appointment)) is None


async def test_owner_tools_are_forbidden_for_customer(
    session_factory: async_sessionmaker[AsyncSession],
    business: BusinessConfig,
) -> None:
    conversation = await _conversation(session_factory, business, CUSTOMER_WA)

    async with session_factory() as session:
        context = ToolContext(
            session=session,
            calendar=FakeCalendar(),
            business=business,
            conversation=conversation,
            wa_id=CUSTOMER_WA,
            now=NOW,
            role="customer",
        )
        result = await execute_tool("get_daily_summary", {}, context)

    assert result["error"] == "forbidden"


async def test_owner_agenda_and_alert_preferences(
    session_factory: async_sessionmaker[AsyncSession],
    business: BusinessConfig,
) -> None:
    conversation = await _conversation(session_factory, business, OWNER_WA)
    start = datetime(2026, 11, 30, 9, 0, tzinfo=TZ)
    async with session_factory() as session:
        session.add(
            Appointment(
                id="owner-appt",
                business_slug=business.slug,
                professional_id="joao",
                service_id="corte-masculino",
                customer_wa_id=CUSTOMER_WA,
                customer_name="Ana",
                starts_at=start.astimezone(UTC),
                ends_at=(start + timedelta(minutes=30)).astimezone(UTC),
                status="confirmed",
                calendar_sync_status="not_configured",
                payment_status="pending",
                payment_amount_cents=4500,
                payment_method="local",
            )
        )
        await session.commit()

    async with session_factory() as session:
        context = ToolContext(
            session=session,
            calendar=FakeCalendar(),
            business=business,
            conversation=conversation,
            wa_id=OWNER_WA,
            now=NOW,
            role="owner",
        )
        today = await execute_tool("list_today_appointments", {}, context)
        summary = await execute_tool("get_daily_summary", {}, context)
        changed = await execute_tool(
            "set_alert_preference",
            {"event_type": "late", "enabled": False},
            context,
        )
        preferences = await execute_tool("list_alert_preferences", {}, context)
        await session.commit()

    assert len(today["appointments"]) == 1
    assert summary["appointments"] == 1
    assert summary["pending_payments"] == 1
    assert changed == {"event_type": "late", "enabled": False}
    assert preferences["preferences"]["late"] is False

    async with session_factory() as session:
        assert (
            await preference_enabled(
                session,
                business_slug=business.slug,
                event_type="late",
            )
            is False
        )
