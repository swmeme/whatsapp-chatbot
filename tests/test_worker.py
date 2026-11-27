from __future__ import annotations

import shutil
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.db.models import Conversation, Job
from app.services.business_config import BusinessRegistry
from app.services.outbox import TextOutbound, enqueue_outbound
from app.services.whatsapp_client import WhatsAppError
from app.worker import Worker

EXAMPLE_PATH = Path(__file__).parents[1] / "examples" / "barbearia.yaml"
BUSINESS = "barbearia-do-joao"
WA_ID = "5511999999999"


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
) -> Worker:
    return Worker(
        settings=settings,
        registry=BusinessRegistry(settings.business_config_dir),
        session_factory=session_factory,
        sender=sender,
    )


async def _add_conversation(
    factory: async_sessionmaker[AsyncSession],
    last_inbound_at: datetime,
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
