from __future__ import annotations

import shutil
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import yaml
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from tests.fakes import FakeCalendar, FakeLLM

from app.agent.llm import LLMResponse, ToolCall
from app.core.config import Settings
from app.db.models import Conversation, Job, LlmUsage, Message
from app.db.queue import enqueue
from app.domain.calendar import CalendarEvent
from app.services.appointments import CALENDAR_CLEANUP_JOB
from app.services.business_config import BusinessRegistry
from app.services.messages import record_inbound
from app.services.outbox import TextOutbound, enqueue_outbound
from app.services.webhook_ingest import INBOUND_MESSAGE_JOB
from app.services.whatsapp_client import WhatsAppError
from app.worker import Worker

EXAMPLE_PATH = Path(__file__).parents[1] / "examples" / "barbearia.yaml"
BUSINESS = "barbearia-do-joao"
WA_ID = "5511888888888"
OWNER_WA_ID = "5511999999999"


class FakeSender:
    def __init__(self, error: Exception | None = None) -> None:
        self.calls: list[dict[str, Any]] = []
        self.error = error

    async def send(
        self,
        *,
        phone_number_id: str,
        access_token: str,
        payload: dict[str, Any],
    ) -> str:
        self.calls.append(
            {
                "phone_number_id": phone_number_id,
                "access_token": access_token,
                "payload": payload,
            }
        )
        if self.error is not None:
            raise self.error
        return "wamid.out"


def _settings(tmp_path: Path, **overrides: Any) -> Settings:
    config_dir = tmp_path / "businesses"
    config_dir.mkdir(exist_ok=True)
    shutil.copy(EXAMPLE_PATH, config_dir / "barbearia.yaml")
    values: dict[str, Any] = {
        "app_env": "test",
        "business_config_dir": config_dir,
        "whatsapp_access_token": "test-token",
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)


def _worker(
    settings: Settings,
    session_factory: async_sessionmaker[AsyncSession],
    sender: FakeSender,
    *,
    llm: FakeLLM | None = None,
    calendar: FakeCalendar | None = None,
) -> Worker:
    return Worker(
        settings=settings,
        registry=BusinessRegistry(settings.business_config_dir),
        session_factory=session_factory,
        sender=sender,
        llm=llm,
        calendar=calendar,
    )


async def _add_conversation(
    factory: async_sessionmaker[AsyncSession],
    last_inbound_at: datetime,
    *,
    state: str = "bot",
    customer_name: str | None = None,
    wa_id: str = WA_ID,
) -> None:
    async with factory() as session:
        session.add(
            Conversation(
                business_slug=BUSINESS,
                wa_id=wa_id,
                state=state,
                customer_name=customer_name,
                last_inbound_at=last_inbound_at,
            )
        )
        await session.commit()


async def _enqueue_inbound(
    factory: async_sessionmaker[AsyncSession],
    *,
    message_id: str = "wamid.in.1",
    message_type: str = "text",
    body: str = "Olá!",
    wa_id: str = WA_ID,
) -> None:
    message: dict[str, Any] = {
        "from": wa_id,
        "id": message_id,
        "timestamp": str(int(datetime.now(UTC).timestamp())),
        "type": message_type,
    }
    if message_type == "text":
        message["text"] = {"body": body}

    async with factory() as session:
        await enqueue(
            session,
            dedupe_key=f"job:message:{message_id}",
            business_slug=BUSINESS,
            kind=INBOUND_MESSAGE_JOB,
            payload={"message": message},
        )
        await session.commit()


async def _enqueue(factory: async_sessionmaker[AsyncSession]) -> None:
    async with factory() as session:
        await enqueue_outbound(
            session,
            business_slug=BUSINESS,
            wa_id=WA_ID,
            message=TextOutbound(body="Olá!"),
            dedupe_key="reply:1",
        )
        await session.commit()


async def _get_job(factory: async_sessionmaker[AsyncSession]) -> Job:
    async with factory() as session:
        job = await session.scalar(select(Job))
    assert job is not None
    return job


async def test_empty_queue_returns_false(
    session_factory: async_sessionmaker[AsyncSession],
    tmp_path: Path,
) -> None:
    worker = _worker(_settings(tmp_path), session_factory, FakeSender())

    assert await worker.run_once() is False


async def test_worker_sends_and_marks_done(
    session_factory: async_sessionmaker[AsyncSession],
    tmp_path: Path,
) -> None:
    await _add_conversation(session_factory, datetime.now(UTC))
    await _enqueue(session_factory)
    sender = FakeSender()

    worker = _worker(_settings(tmp_path), session_factory, sender)
    assert await worker.run_once() is True

    assert len(sender.calls) == 1
    assert sender.calls[0]["phone_number_id"] == "123456789012345"
    assert sender.calls[0]["access_token"] == "test-token"
    assert sender.calls[0]["payload"]["text"]["body"] == "Olá!"

    job = await _get_job(session_factory)
    assert job.status == "done"
    assert job.locked_by is None


async def test_window_closed_at_send_time_fails_job(
    session_factory: async_sessionmaker[AsyncSession],
    tmp_path: Path,
) -> None:
    await _add_conversation(session_factory, datetime.now(UTC))
    await _enqueue(session_factory)

    async with session_factory() as session:
        conversation = await session.scalar(select(Conversation))
        assert conversation is not None
        conversation.last_inbound_at = datetime.now(UTC) - timedelta(hours=30)
        await session.commit()

    sender = FakeSender()
    worker = _worker(_settings(tmp_path), session_factory, sender)
    await worker.run_once()

    assert sender.calls == []
    job = await _get_job(session_factory)
    assert job.status == "failed"
    assert job.last_error == "window_closed"


async def test_retryable_error_schedules_retry(
    session_factory: async_sessionmaker[AsyncSession],
    tmp_path: Path,
) -> None:
    await _add_conversation(session_factory, datetime.now(UTC))
    await _enqueue(session_factory)
    sender = FakeSender(WhatsAppError("rate limit", status_code=429, code=130429, retryable=True))

    worker = _worker(
        _settings(tmp_path, worker_backoff_seconds=10, worker_max_attempts=5),
        session_factory,
        sender,
    )
    await worker.run_once()

    job = await _get_job(session_factory)
    assert job.status == "pending"
    assert job.attempts == 1
    assert job.last_error == "whatsapp_error:429:130429"


async def test_exhausted_retries_become_dead_letter(
    session_factory: async_sessionmaker[AsyncSession],
    tmp_path: Path,
) -> None:
    await _add_conversation(session_factory, datetime.now(UTC))
    await _enqueue(session_factory)
    sender = FakeSender(WhatsAppError("rate limit", status_code=429, code=130429, retryable=True))

    worker = _worker(
        _settings(tmp_path, worker_max_attempts=1),
        session_factory,
        sender,
    )
    await worker.run_once()

    job = await _get_job(session_factory)
    assert job.status == "failed"
    assert job.last_error == "whatsapp_error:429:130429"


async def test_missing_access_token_fails_job(
    session_factory: async_sessionmaker[AsyncSession],
    tmp_path: Path,
) -> None:
    await _add_conversation(session_factory, datetime.now(UTC))
    await _enqueue(session_factory)

    sender = FakeSender()
    worker = _worker(
        _settings(tmp_path, whatsapp_access_token=None),
        session_factory,
        sender,
    )
    await worker.run_once()

    assert sender.calls == []
    job = await _get_job(session_factory)
    assert job.status == "failed"
    assert job.last_error == "whatsapp_access_token_missing"


async def _jobs(factory: async_sessionmaker[AsyncSession]) -> list[Job]:
    async with factory() as session:
        return list(await session.scalars(select(Job)))


async def test_inbound_runs_agent_and_sends_reply(
    session_factory: async_sessionmaker[AsyncSession],
    tmp_path: Path,
) -> None:
    await _add_conversation(session_factory, datetime.now(UTC))
    await _enqueue_inbound(session_factory)
    llm = FakeLLM([LLMResponse(content="Olá! Como posso ajudar?", tool_calls=())])
    sender = FakeSender()

    worker = _worker(_settings(tmp_path), session_factory, sender, llm=llm)
    assert await worker.run_once() is True
    assert await worker.run_once() is True

    assert len(llm.calls) == 1
    assert len(sender.calls) == 1
    assert sender.calls[0]["payload"]["text"]["body"] == "Olá! Como posso ajudar?"

    async with session_factory() as session:
        messages = list(await session.scalars(select(Message)))
    assert any(
        message.direction == "outbound" and message.content == "Olá! Como posso ajudar?"
        for message in messages
    )


async def test_handoff_sets_human_state_and_alerts_owner(
    session_factory: async_sessionmaker[AsyncSession],
    tmp_path: Path,
) -> None:
    await _add_conversation(session_factory, datetime.now(UTC), customer_name="Ana")
    await _enqueue_inbound(session_factory)
    llm = FakeLLM(
        [
            LLMResponse(
                content=None,
                tool_calls=(
                    ToolCall(
                        id="call-1",
                        name="transfer_to_human",
                        arguments={"reason": "cliente pediu o dono"},
                    ),
                ),
            )
        ]
    )
    sender = FakeSender()

    worker = _worker(_settings(tmp_path), session_factory, sender, llm=llm)
    await worker.run_once()

    async with session_factory() as session:
        conversation = await session.scalar(select(Conversation))
    assert conversation is not None
    assert conversation.state == "human"

    pending = [job for job in await _jobs(session_factory) if job.kind == "outbound_message"]
    assert len(pending) == 2

    await worker.run_once()
    await worker.run_once()

    payload_types = [call["payload"]["type"] for call in sender.calls]
    assert "text" in payload_types
    assert "template" in payload_types
    template_call = next(call for call in sender.calls if call["payload"]["type"] == "template")
    assert template_call["payload"]["template"]["name"] == "alerta_atendimento_humano"


async def test_inbound_is_ignored_when_conversation_is_human(
    session_factory: async_sessionmaker[AsyncSession],
    tmp_path: Path,
) -> None:
    await _add_conversation(session_factory, datetime.now(UTC), state="human")
    await _enqueue_inbound(session_factory)
    sender = FakeSender()

    worker = _worker(_settings(tmp_path), session_factory, sender, llm=FakeLLM([]))
    await worker.run_once()

    jobs = await _jobs(session_factory)
    assert len(jobs) == 1
    assert jobs[0].status == "done"
    assert sender.calls == []


async def test_non_text_message_is_handed_off(
    session_factory: async_sessionmaker[AsyncSession],
    tmp_path: Path,
) -> None:
    await _add_conversation(session_factory, datetime.now(UTC))
    await _enqueue_inbound(session_factory, message_type="audio")
    sender = FakeSender()

    worker = _worker(_settings(tmp_path), session_factory, sender)
    await worker.run_once()

    async with session_factory() as session:
        conversation = await session.scalar(select(Conversation))
    assert conversation is not None
    assert conversation.state == "human"

    outbound = [job for job in await _jobs(session_factory) if job.kind == "outbound_message"]
    assert len(outbound) == 2


async def test_inbound_without_llm_fails(
    session_factory: async_sessionmaker[AsyncSession],
    tmp_path: Path,
) -> None:
    await _add_conversation(session_factory, datetime.now(UTC))
    await _enqueue_inbound(session_factory)
    sender = FakeSender()

    worker = _worker(_settings(tmp_path), session_factory, sender)
    await worker.run_once()

    job = await _get_job(session_factory)
    assert job.status == "failed"
    assert job.last_error == "llm_not_configured"


async def test_lgpd_delete_command_removes_conversation(
    session_factory: async_sessionmaker[AsyncSession],
    tmp_path: Path,
) -> None:
    await _add_conversation(session_factory, datetime.now(UTC), customer_name="Ana")
    await _enqueue_inbound(session_factory, body="apagar meus dados")
    sender = FakeSender()

    worker = _worker(_settings(tmp_path), session_factory, sender, llm=FakeLLM([]))
    await worker.run_once()

    assert len(sender.calls) == 1
    assert "dados" in sender.calls[0]["payload"]["text"]["body"].lower()

    async with session_factory() as session:
        conversation = await session.scalar(select(Conversation))
        messages = await session.scalar(select(Message))
    assert conversation is None
    assert messages is None

    job = await _get_job(session_factory)
    assert job.status == "done"


async def test_lgpd_export_command_sends_data(
    session_factory: async_sessionmaker[AsyncSession],
    tmp_path: Path,
) -> None:
    await _add_conversation(session_factory, datetime.now(UTC), customer_name="Ana")
    async with session_factory() as session:
        conversation = await session.scalar(select(Conversation))
        assert conversation is not None
        await record_inbound(
            session,
            business_slug=BUSINESS,
            conversation_id=conversation.id,
            wa_message_id="wamid.export.1",
            content="Olá, quero exportar",
        )
        await session.commit()

    await _enqueue_inbound(session_factory, body="exportar meus dados", message_id="wamid.export.2")
    sender = FakeSender()

    worker = _worker(_settings(tmp_path), session_factory, sender, llm=FakeLLM([]))
    await worker.run_once()

    assert len(sender.calls) == 1
    exported = sender.calls[0]["payload"]["text"]["body"]
    assert '"messages"' in exported
    assert "Olá, quero exportar" in exported

    async with session_factory() as session:
        conversation = await session.scalar(select(Conversation))
    assert conversation is not None


async def test_budget_exceeded_hands_off(
    session_factory: async_sessionmaker[AsyncSession],
    tmp_path: Path,
) -> None:
    await _add_conversation(session_factory, datetime.now(UTC))
    async with session_factory() as session:
        session.add(
            LlmUsage(
                business_slug=BUSINESS,
                conversation_id=None,
                prompt_tokens=1000,
                completion_tokens=0,
                total_tokens=1000,
                cost_usd=0.0,
            )
        )
        await session.commit()

    await _enqueue_inbound(session_factory)
    sender = FakeSender()
    llm = FakeLLM([])

    worker = _worker(
        _settings(tmp_path, llm_daily_token_limit=1000),
        session_factory,
        sender,
        llm=llm,
    )
    await worker.run_once()

    async with session_factory() as session:
        conversation = await session.scalar(select(Conversation))
    assert conversation is not None
    assert conversation.state == "human"
    assert llm.calls == []

    outbound = [job for job in await _jobs(session_factory) if job.kind == "outbound_message"]
    assert len(outbound) == 2


async def test_opt_out_command_sets_marketing_opt_out(
    session_factory: async_sessionmaker[AsyncSession],
    tmp_path: Path,
) -> None:
    await _add_conversation(session_factory, datetime.now(UTC))
    await _enqueue_inbound(session_factory, body="parar mensagens")
    sender = FakeSender()

    worker = _worker(_settings(tmp_path), session_factory, sender, llm=FakeLLM([]))
    await worker.run_once()

    async with session_factory() as session:
        conversation = await session.scalar(select(Conversation))
    assert conversation is not None
    assert conversation.marketing_opt_out_at is not None
    assert len(sender.calls) == 1
    assert "reativação" in sender.calls[0]["payload"]["text"]["body"]


async def test_opt_in_command_clears_marketing_opt_out(
    session_factory: async_sessionmaker[AsyncSession],
    tmp_path: Path,
) -> None:
    await _add_conversation(session_factory, datetime.now(UTC))
    async with session_factory() as session:
        conversation = await session.scalar(select(Conversation))
        assert conversation is not None
        conversation.marketing_opt_out_at = datetime.now(UTC)
        await session.commit()

    await _enqueue_inbound(session_factory, body="quero receber")
    sender = FakeSender()

    worker = _worker(_settings(tmp_path), session_factory, sender, llm=FakeLLM([]))
    await worker.run_once()

    async with session_factory() as session:
        conversation = await session.scalar(select(Conversation))
    assert conversation is not None
    assert conversation.marketing_opt_out_at is None


async def test_business_token_env_is_used(
    session_factory: async_sessionmaker[AsyncSession],
    tmp_path: Path,
    monkeypatch,
) -> None:
    settings = _settings(tmp_path)
    config_path = settings.business_config_dir / "barbearia.yaml"
    data = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    data["whatsapp_token_env"] = "WHATSAPP_TOKEN_TEST"
    config_path.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")
    monkeypatch.setenv("WHATSAPP_TOKEN_TEST", "tenant-token")

    await _add_conversation(session_factory, datetime.now(UTC))
    await _enqueue(session_factory)
    sender = FakeSender()

    worker = _worker(settings, session_factory, sender)
    await worker.run_once()

    assert sender.calls[0]["access_token"] == "tenant-token"


async def test_worker_retention_removes_old_messages(
    session_factory: async_sessionmaker[AsyncSession],
    tmp_path: Path,
) -> None:
    await _add_conversation(session_factory, datetime.now(UTC))
    async with session_factory() as session:
        conversation = await session.scalar(select(Conversation))
        assert conversation is not None
        session.add(
            Message(
                business_slug=BUSINESS,
                conversation_id=conversation.id,
                wa_message_id="wamid.old",
                direction="inbound",
                role="user",
                content="antiga",
                created_at=datetime.now(UTC) - timedelta(days=30),
            )
        )
        await session.commit()

    worker = _worker(
        _settings(tmp_path, data_retention_days=1),
        session_factory,
        FakeSender(),
    )
    await worker._maybe_purge()

    async with session_factory() as session:
        message = await session.scalar(select(Message))
    assert message is None


async def test_calendar_cleanup_job_deletes_event(
    session_factory: async_sessionmaker[AsyncSession],
    tmp_path: Path,
) -> None:
    now = datetime.now(UTC)
    calendar = FakeCalendar(
        events=[CalendarEvent(id="evt-1", start=now, end=now + timedelta(minutes=30))]
    )
    async with session_factory() as session:
        await enqueue(
            session,
            dedupe_key="calendar-cleanup:evt-1",
            business_slug=BUSINESS,
            kind=CALENDAR_CLEANUP_JOB,
            payload={"calendar_id": "calendar-id", "event_id": "evt-1"},
        )
        await session.commit()

    worker = _worker(
        _settings(tmp_path),
        session_factory,
        FakeSender(),
        calendar=calendar,
    )
    await worker.run_once()

    assert "evt-1" in calendar.deleted
    job = await _get_job(session_factory)
    assert job.status == "done"


async def test_owner_message_routes_to_owner_agent(
    session_factory: async_sessionmaker[AsyncSession],
    tmp_path: Path,
) -> None:
    await _add_conversation(
        session_factory,
        datetime.now(UTC),
        wa_id=OWNER_WA_ID,
        customer_name="Dono",
    )
    await _enqueue_inbound(
        session_factory,
        message_id="wamid.owner.1",
        body="Qual a agenda de hoje?",
        wa_id=OWNER_WA_ID,
    )
    llm = FakeLLM(
        [
            LLMResponse(
                content=None,
                tool_calls=(ToolCall(id="call-1", name="list_today_appointments", arguments={}),),
            ),
            LLMResponse(content="Hoje não há agendamentos.", tool_calls=()),
        ]
    )
    sender = FakeSender()

    worker = _worker(_settings(tmp_path), session_factory, sender, llm=llm)
    await worker.run_once()
    await worker.run_once()

    assert "operacional" in llm.calls[0]["messages"][0]["content"]
    assert sender.calls
    assert sender.calls[0]["payload"]["to"] == OWNER_WA_ID
    assert sender.calls[0]["payload"]["text"]["body"] == "Hoje não há agendamentos."
