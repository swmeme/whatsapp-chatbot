from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.models import Job
from app.db.queue import claim_next, enqueue, mark_done, mark_failed


async def _job_count(factory: async_sessionmaker[AsyncSession]) -> int:
    async with factory() as session:
        total = await session.scalar(select(func.count()).select_from(Job))
    return int(total or 0)


async def test_enqueue_is_idempotent(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with session_factory() as session:
        first = await enqueue(
            session,
            dedupe_key="job:1",
            business_slug="barbearia-do-joao",
            kind="inbound_message",
            payload={"message": {"id": "1"}},
        )
        second = await enqueue(
            session,
            dedupe_key="job:1",
            business_slug="barbearia-do-joao",
            kind="inbound_message",
            payload={"message": {"id": "1"}},
        )
        await session.commit()

    assert first is not None
    assert second is None
    assert await _job_count(session_factory) == 1


async def test_claim_moves_job_to_processing(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with session_factory() as session:
        await enqueue(
            session,
            dedupe_key="job:1",
            business_slug="barbearia-do-joao",
            kind="inbound_message",
            payload={"message": {"id": "1"}},
        )
        await session.commit()

    async with session_factory() as session:
        claimed = await claim_next(session, worker_id="worker-1", kinds=("inbound_message",))

    assert claimed is not None
    assert claimed.status == "processing"
    assert claimed.locked_by == "worker-1"
    assert claimed.attempts == 1

    async with session_factory() as session:
        assert await claim_next(session, worker_id="worker-2", kinds=("inbound_message",)) is None

    async with session_factory() as session:
        job = await session.scalar(select(Job))
        assert job is not None
        await mark_done(session, job)

    async with session_factory() as session:
        job = await session.scalar(select(Job))
    assert job is not None
    assert job.status == "done"


async def test_stale_processing_job_is_recovered(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with session_factory() as session:
        await enqueue(
            session,
            dedupe_key="job:1",
            business_slug="barbearia-do-joao",
            kind="inbound_message",
            payload={"message": {"id": "1"}},
        )
        await session.commit()

    async with session_factory() as session:
        job = await session.scalar(select(Job))
        assert job is not None
        job.status = "processing"
        job.attempts = 1
        job.locked_at = datetime.now(UTC) - timedelta(minutes=30)
        job.locked_by = "crashed-worker"
        await session.commit()

    async with session_factory() as session:
        recovered = await claim_next(session, worker_id="worker-2", kinds=("inbound_message",))

    assert recovered is not None
    assert recovered.locked_by == "worker-2"
    assert recovered.attempts == 2


async def test_failed_job_can_be_retried(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async with session_factory() as session:
        await enqueue(
            session,
            dedupe_key="job:1",
            business_slug="barbearia-do-joao",
            kind="inbound_message",
            payload={"message": {"id": "1"}},
        )
        await session.commit()

    async with session_factory() as session:
        job = await claim_next(session, worker_id="worker-1", kinds=("inbound_message",))
        assert job is not None
        await mark_failed(session, job, error="temporary", retry_in=timedelta(seconds=0))

    async with session_factory() as session:
        retried = await claim_next(session, worker_id="worker-2", kinds=("inbound_message",))

    assert retried is not None
    assert retried.attempts == 2
