"""Per-customer anti-spam window."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.db.models import Message


async def is_rate_limited(
    session: AsyncSession,
    *,
    conversation_id: int,
    settings: Settings,
    now: datetime | None = None,
) -> bool:
    cutoff = (now or datetime.now(UTC)) - timedelta(seconds=settings.antispam_window_seconds)
    count = await session.scalar(
        select(func.count())
        .select_from(Message)
        .where(
            Message.conversation_id == conversation_id,
            Message.direction == "inbound",
            Message.created_at >= cutoff,
        )
    )
    return int(count or 0) >= settings.antispam_max_messages_per_minute
