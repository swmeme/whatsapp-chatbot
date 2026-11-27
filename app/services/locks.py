"""In-process locks that serialize bookings per professional."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Iterable
from contextlib import asynccontextmanager

_LOCKS: dict[tuple[int, str, str], asyncio.Lock] = {}


def _lock_for(business_slug: str, professional_id: str) -> asyncio.Lock:
    loop_id = id(asyncio.get_running_loop())
    key = (loop_id, business_slug, professional_id)
    lock = _LOCKS.get(key)
    if lock is None:
        lock = asyncio.Lock()
        _LOCKS[key] = lock
    return lock


@asynccontextmanager
async def professional_locks(
    business_slug: str,
    professional_ids: Iterable[str],
) -> AsyncIterator[None]:
    """Acquire locks in a stable order to avoid deadlocks between reschedules."""

    keys = sorted({(business_slug, professional_id) for professional_id in professional_ids})
    locks = [_lock_for(business, professional) for business, professional in keys]
    acquired: list[asyncio.Lock] = []
    try:
        for lock in locks:
            await lock.acquire()
            acquired.append(lock)
        yield
    finally:
        for lock in reversed(acquired):
            lock.release()
