from __future__ import annotations

from datetime import UTC, datetime

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent.llm import TokenUsage
from app.core.config import Settings
from app.db.models import BudgetAlert
from app.domain.business import BusinessConfig
from app.services.budget import (
    BudgetExceeded,
    ensure_budget,
    get_budget_status,
    record_usage,
)

NOW = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)


def _settings(**overrides: object) -> Settings:
    values: dict[str, object] = {
        "app_env": "test",
        "llm_daily_token_limit": 1000,
        "llm_input_cost_per_1m_usd": 0.0,
        "llm_output_cost_per_1m_usd": 0.0,
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)


async def test_thresholds_are_emitted_once(
    session_factory: async_sessionmaker[AsyncSession],
    business: BusinessConfig,
) -> None:
    settings = _settings()

    async with session_factory() as session:
        first = await record_usage(
            session,
            settings,
            business,
            conversation_id=None,
            usage=TokenUsage(total_tokens=300),
            now=NOW,
        )
        duplicate = await record_usage(
            session,
            settings,
            business,
            conversation_id=None,
            usage=TokenUsage(total_tokens=0),
            now=NOW,
        )
        second = await record_usage(
            session,
            settings,
            business,
            conversation_id=None,
            usage=TokenUsage(total_tokens=300),
            now=NOW,
        )
        third = await record_usage(
            session,
            settings,
            business,
            conversation_id=None,
            usage=TokenUsage(total_tokens=200),
            now=NOW,
        )
        fourth = await record_usage(
            session,
            settings,
            business,
            conversation_id=None,
            usage=TokenUsage(total_tokens=200),
            now=NOW,
        )
        await session.commit()

    assert first == [25]
    assert duplicate == []
    assert second == [50]
    assert third == [80]
    assert fourth == [100]

    async with session_factory() as session:
        thresholds = list(
            await session.scalars(select(BudgetAlert.threshold).order_by("threshold"))
        )
    assert thresholds == [25, 50, 80, 100]


async def test_exhausted_budget_blocks_further_calls(
    session_factory: async_sessionmaker[AsyncSession],
    business: BusinessConfig,
) -> None:
    settings = _settings()

    async with session_factory() as session:
        await record_usage(
            session,
            settings,
            business,
            conversation_id=None,
            usage=TokenUsage(total_tokens=1000),
            now=NOW,
        )
        await session.commit()

        with pytest.raises(BudgetExceeded):
            await ensure_budget(
                session,
                settings,
                business_slug=business.slug,
                now=NOW,
            )


async def test_cost_limit_is_tracked(
    session_factory: async_sessionmaker[AsyncSession],
    business: BusinessConfig,
) -> None:
    settings = _settings(
        llm_daily_token_limit=1_000_000,
        llm_daily_cost_limit_usd=1.0,
        llm_input_cost_per_1m_usd=1.0,
    )

    async with session_factory() as session:
        crossed = await record_usage(
            session,
            settings,
            business,
            conversation_id=None,
            usage=TokenUsage(prompt_tokens=600_000, total_tokens=600_000),
            now=NOW,
        )
        await session.commit()

        status = await get_budget_status(
            session,
            settings,
            business_slug=business.slug,
            now=NOW,
        )

    assert crossed == [25, 50]
    assert status.cost_used == pytest.approx(0.6)
    assert status.ratio == pytest.approx(0.6)


async def test_usage_is_recorded_for_the_day(
    session_factory: async_sessionmaker[AsyncSession],
    business: BusinessConfig,
) -> None:
    settings = _settings()

    async with session_factory() as session:
        await record_usage(
            session,
            settings,
            business,
            conversation_id=None,
            usage=TokenUsage(total_tokens=10),
            now=NOW,
        )
        await session.commit()

        status = await get_budget_status(
            session,
            settings,
            business_slug=business.slug,
            now=NOW,
        )

    assert status.token_used == 10
    assert status.ratio == pytest.approx(0.01)
