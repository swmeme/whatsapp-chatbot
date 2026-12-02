from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from tests.fakes import FakeCalendar, FakeLLM

from app.agent.agent import Agent
from app.agent.llm import LLMResponse, ToolCall
from app.agent.tools import TOOL_DEFINITIONS, ToolContext, execute_tool
from app.core.config import Settings
from app.db.models import Appointment, Conversation, Job
from app.domain.business import BusinessConfig
from app.services.conversations import touch_inbound

TZ = ZoneInfo("America/Sao_Paulo")
NOW = datetime(2026, 11, 30, 6, 0, tzinfo=TZ)
WA_ID = "5511999999999"


def _settings() -> Settings:
    return Settings(
        _env_file=None,
        app_env="test",
        llm_max_tool_rounds=4,
        llm_history_messages=20,
    )


async def _conversation(
    factory: async_sessionmaker[AsyncSession],
    business: BusinessConfig,
) -> Conversation:
    async with factory() as session:
        conversation = await touch_inbound(
            session,
            business_slug=business.slug,
            wa_id=WA_ID,
            occurred_at=datetime.now(UTC),
            customer_name="Ana",
        )
        await session.commit()
        return conversation


async def test_agent_executes_tool_and_returns_reply(
    session_factory: async_sessionmaker[AsyncSession],
    business: BusinessConfig,
) -> None:
    conversation = await _conversation(session_factory, business)
    llm = FakeLLM(
        [
            LLMResponse(
                content=None,
                tool_calls=(ToolCall(id="call-1", name="list_services", arguments={}),),
            ),
            LLMResponse(content="Temos corte e barba.", tool_calls=()),
        ]
    )
    agent = Agent(llm=llm, settings=_settings())

    async with session_factory() as session:
        result = await agent.run(
            session=session,
            calendar=FakeCalendar(),
            business=business,
            conversation=conversation,
            wa_id=WA_ID,
            user_text="Quais serviços vocês têm?",
            now=NOW,
        )

    assert result.reply == "Temos corte e barba."
    assert result.handoff_reason is None
    assert llm.calls[0]["tools"] == TOOL_DEFINITIONS
    tool_messages = [item for item in llm.calls[1]["messages"] if item["role"] == "tool"]
    assert tool_messages
    assert "corte-masculino" in tool_messages[0]["content"]


async def test_agent_books_appointment_via_tools(
    session_factory: async_sessionmaker[AsyncSession],
    business: BusinessConfig,
) -> None:
    conversation = await _conversation(session_factory, business)
    calendar = FakeCalendar()
    llm = FakeLLM(
        [
            LLMResponse(
                content=None,
                tool_calls=(
                    ToolCall(
                        id="call-1",
                        name="list_availability",
                        arguments={"service_id": "corte-masculino", "date": "2026-12-01"},
                    ),
                ),
            ),
            LLMResponse(
                content=None,
                tool_calls=(
                    ToolCall(
                        id="call-2",
                        name="book_appointment",
                        arguments={
                            "service_id": "corte-masculino",
                            "professional_id": "joao",
                            "start": "2026-12-01T09:00:00-03:00",
                            "customer_name": "Ana",
                        },
                    ),
                ),
            ),
            LLMResponse(
                content="Pronto! Corte masculino terça às 9h com o João.",
                tool_calls=(),
            ),
        ]
    )
    agent = Agent(llm=llm, settings=_settings())

    async with session_factory() as session:
        result = await agent.run(
            session=session,
            calendar=calendar,
            business=business,
            conversation=conversation,
            wa_id=WA_ID,
            user_text="Quero corte terça às 9h.",
            now=NOW,
        )
        appointment = await session.scalar(select(Appointment))

    assert result.reply is not None
    assert appointment is not None
    assert appointment.customer_wa_id == WA_ID
    assert appointment.professional_id == "joao"
    assert appointment.status == "confirmed"
    assert calendar.created


async def test_agent_returns_handoff_without_final_reply(
    session_factory: async_sessionmaker[AsyncSession],
    business: BusinessConfig,
) -> None:
    conversation = await _conversation(session_factory, business)
    llm = FakeLLM(
        [
            LLMResponse(
                content=None,
                tool_calls=(
                    ToolCall(
                        id="call-1",
                        name="transfer_to_human",
                        arguments={"reason": "cliente pediu para falar com uma pessoa"},
                    ),
                ),
            )
        ]
    )
    agent = Agent(llm=llm, settings=_settings())

    async with session_factory() as session:
        result = await agent.run(
            session=session,
            calendar=FakeCalendar(),
            business=business,
            conversation=conversation,
            wa_id=WA_ID,
            user_text="Quero falar com o dono.",
            now=NOW,
        )

    assert result.reply is None
    assert result.handoff_reason == "cliente pediu para falar com uma pessoa"
    assert len(llm.calls) == 1


async def test_cancel_tool_rejects_another_customers_appointment(
    session_factory: async_sessionmaker[AsyncSession],
    business: BusinessConfig,
) -> None:
    conversation = await _conversation(session_factory, business)
    start = datetime.combine(date(2026, 12, 1), time(10, 0), tzinfo=TZ)
    async with session_factory() as session:
        session.add(
            Appointment(
                id="other-appointment",
                business_slug=business.slug,
                professional_id="joao",
                service_id="corte-masculino",
                customer_wa_id="5511888888888",
                customer_name="Outra pessoa",
                starts_at=start.astimezone(UTC),
                ends_at=(start + timedelta(minutes=30)).astimezone(UTC),
                status="confirmed",
                calendar_sync_status="not_configured",
            )
        )
        await session.commit()

    async with session_factory() as session:
        context = ToolContext(
            session=session,
            calendar=FakeCalendar(),
            business=business,
            conversation=conversation,
            wa_id=WA_ID,
            now=NOW,
        )
        result = await execute_tool(
            "cancel_appointment",
            {"appointment_id": "other-appointment"},
            context,
        )

    assert result == {"error": "appointment_not_found", "message": "agendamento não encontrado"}


async def test_confirm_and_notify_late_tools(
    session_factory: async_sessionmaker[AsyncSession],
    business: BusinessConfig,
) -> None:
    conversation = await _conversation(session_factory, business)
    start = NOW + timedelta(hours=1)
    async with session_factory() as session:
        await touch_inbound(
            session,
            business_slug=business.slug,
            wa_id=business.owner_wa_id,
            occurred_at=datetime.now(UTC),
        )
        session.add(
            Appointment(
                id="appt-tools",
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
        await session.commit()

    async with session_factory() as session:
        context = ToolContext(
            session=session,
            calendar=FakeCalendar(),
            business=business,
            conversation=conversation,
            wa_id=WA_ID,
            now=NOW,
        )
        confirmed = await execute_tool("confirm_appointment", {}, context)
        late = await execute_tool("notify_late", {"minutes": 10}, context)
        await session.commit()

    assert confirmed["status"] == "confirmed"
    assert late["status"] == "late_notified"
    assert late["minutes"] == 10

    async with session_factory() as session:
        appointment = await session.get(Appointment, "appt-tools")
        jobs = list(await session.scalars(select(Job)))
    assert appointment is not None
    assert appointment.attendance_confirmed_at is not None
    assert appointment.late_minutes == 10
    assert any(job.kind == "outbound_message" for job in jobs)
