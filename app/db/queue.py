"""Persistent queue helpers.

SQLite has a single writer, so claims are short transactions. The conditional UPDATE
guarantees that two workers cannot claim the same job. The same contract works on
PostgreSQL later.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any, cast

from sqlalchemy import select, update
from sqlalchemy.engine import CursorResult
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Job

PENDING = "pending"
PROCESSING = "processing"
DONE = "done"
FAILED = "failed"


async def enqueue(
    session: AsyncSession,
    *,
    dedupe_key: str,
    business_slug: str,
    kind: str,
    payload: dict[str, Any],
    available_at: datetime | None = None,
) -> Job | None:
    """Insert a job unless one with the same dedupe key already exists.

    Returns the new job, or ``None`` when the key was already present. The caller is
    responsible for committing the surrounding transaction.
    """

    existing = await session.scalar(select(Job.id).where(Job.dedupe_key == dedupe_key))
    if existing is not None:
        return None

    job = Job(
        dedupe_key=dedupe_key,
        business_slug=business_slug,
        kind=kind,
        payload=payload,
        available_at=available_at or datetime.now(UTC),
    )
    session.add(job)
    await session.flush()
    return job


async def claim_next(
    session: AsyncSession,
    *,
    worker_id: str,
    kinds: tuple[str, ...],
    lock_timeout: timedelta = timedelta(minutes=5),
) -> Job | None:
    """Claim the oldest available job. Returns ``None`` when the queue is empty."""

    now = datetime.now(UTC)

    # Recover jobs abandoned by a crashed worker before claiming a new one.
    await session.execute(
        update(Job)
        .where(Job.status == PROCESSING, Job.locked_at < now - lock_timeout)
        .values(status=PENDING, locked_at=None, locked_by=None)
    )

    for _ in range(5):
        job = await session.scalar(
            select(Job)
            .where(Job.status == PENDING, Job.available_at <= now, Job.kind.in_(kinds))
            .order_by(Job.available_at, Job.id)
            .limit(1)
        )
        if job is None:
            await session.commit()
            return None

        result = cast(
            CursorResult[Any],
            await session.execute(
                update(Job)
                .where(Job.id == job.id, Job.status == PENDING)
                .values(
                    status=PROCESSING,
                    locked_at=now,
                    locked_by=worker_id,
                    attempts=Job.attempts + 1,
                )
            ),
        )
        await session.commit()
        if result.rowcount == 1:
            await session.refresh(job)
            return job

    return None


async def mark_done(session: AsyncSession, job: Job) -> None:
    job.status = DONE
    job.locked_at = None
    job.locked_by = None
    job.last_error = None
    await session.commit()


async def mark_failed(
    session: AsyncSession,
    job: Job,
    *,
    error: str,
    retry_in: timedelta | None = None,
) -> None:
    job.last_error = error[:2000]
    if retry_in is None:
        job.status = FAILED
    else:
        job.status = PENDING
        job.available_at = datetime.now(UTC) + retry_in
    job.locked_at = None
    job.locked_by = None
    await session.commit()
