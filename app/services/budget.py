"""Daily token/cost budgets and threshold alerts."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta

import structlog
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.llm import TokenUsage
from app.core.config import Settings
from app.db.models import BudgetAlert, LlmUsage
from app.domain.business import BusinessConfig
from app.services.outbox import (
    TemplateOutbound,
    TextOutbound,
    WindowClosedError,
    enqueue_outbound,
)

logger = structlog.get_logger(__name__)

THRESHOLDS = (25, 50, 80, 100)


class BudgetExceeded(Exception):
    pass


@dataclass(frozen=True)
class BudgetStatus:
    period: str
    token_used: int
    token_limit: int
    cost_used: float
    cost_limit: float | None
    ratio: float


async def get_budget_status(
    session: AsyncSession,
    settings: Settings,
    *,
    business_slug: str,
    now: datetime,
) -> BudgetStatus:
    period = now.astimezone(UTC).date().isoformat()
    start = datetime.combine(date.fromisoformat(period), time.min, tzinfo=UTC)
    end = start + timedelta(days=1)

    row = await session.execute(
        select(
            func.coalesce(func.sum(LlmUsage.total_tokens), 0),
            func.coalesce(func.sum(LlmUsage.cost_usd), 0.0),
        ).where(
            LlmUsage.business_slug == business_slug,
            LlmUsage.created_at >= start,
            LlmUsage.created_at < end,
        )
    )
    token_used, cost_used = row.one()
    token_used = int(token_used or 0)
    cost_used = float(cost_used or 0.0)

    ratio = token_used / settings.llm_daily_token_limit
    if settings.llm_daily_cost_limit_usd:
        ratio = max(ratio, cost_used / settings.llm_daily_cost_limit_usd)

    return BudgetStatus(
        period=period,
        token_used=token_used,
        token_limit=settings.llm_daily_token_limit,
        cost_used=cost_used,
        cost_limit=settings.llm_daily_cost_limit_usd,
        ratio=ratio,
    )


async def ensure_budget(
    session: AsyncSession,
    settings: Settings,
    *,
    business_slug: str,
    now: datetime,
) -> BudgetStatus:
    status = await get_budget_status(
        session,
        settings,
        business_slug=business_slug,
        now=now,
    )
    if status.ratio >= 1.0:
        raise BudgetExceeded(
            f"daily LLM budget exhausted for {business_slug}: "
            f"{status.token_used}/{status.token_limit} tokens"
        )
    return status


async def record_usage(
    session: AsyncSession,
    settings: Settings,
    business: BusinessConfig,
    *,
    conversation_id: int | None,
    usage: TokenUsage,
    now: datetime,
) -> list[int]:
    cost = (
        usage.prompt_tokens / 1_000_000 * settings.llm_input_cost_per_1m_usd
        + usage.completion_tokens / 1_000_000 * settings.llm_output_cost_per_1m_usd
    )
    session.add(
        LlmUsage(
            business_slug=business.slug,
            conversation_id=conversation_id,
            prompt_tokens=usage.prompt_tokens,
            completion_tokens=usage.completion_tokens,
            total_tokens=usage.total_tokens,
            cost_usd=cost,
            created_at=now,
        )
    )
    await session.flush()

    status = await get_budget_status(
        session,
        settings,
        business_slug=business.slug,
        now=now,
    )
    crossed: list[int] = []
    for threshold in THRESHOLDS:
        if status.ratio * 100 < threshold:
            continue
        try:
            async with session.begin_nested():
                session.add(
                    BudgetAlert(
                        business_slug=business.slug,
                        period=status.period,
                        threshold=threshold,
                    )
                )
                await session.flush()
        except IntegrityError:
            continue
        crossed.append(threshold)
        logger.warning(
            "llm_budget_threshold",
            business_slug=business.slug,
            threshold=threshold,
            token_used=status.token_used,
            token_limit=status.token_limit,
            cost_used=round(status.cost_used, 6),
        )
        await _enqueue_alert(session, business, status, threshold, settings)

    return crossed


async def _enqueue_alert(
    session: AsyncSession,
    business: BusinessConfig,
    status: BudgetStatus,
    threshold: int,
    settings: Settings,
) -> None:
    if settings.budget_alert_template:
        template = TemplateOutbound(
            name=settings.budget_alert_template,
            language="pt_BR",
            components=[
                {
                    "type": "body",
                    "parameters": [
                        {"type": "text", "text": business.display_name},
                        {"type": "text", "text": str(threshold)},
                        {"type": "text", "text": str(status.token_used)},
                        {"type": "text", "text": str(status.token_limit)},
                    ],
                }
            ],
        )
        try:
            await enqueue_outbound(
                session,
                business_slug=business.slug,
                wa_id=business.owner_wa_id,
                message=template,
                dedupe_key=f"budget-alert:{status.period}:{threshold}",
            )
        except Exception:
            logger.exception(
                "llm_budget_alert_failed",
                business_slug=business.slug,
                threshold=threshold,
            )
        return

    cost = f"US$ {status.cost_used:.4f}"
    body = (
        f"Alerta de consumo da {business.display_name}: {threshold}% do limite diário de LLM. "
        f"Tokens: {status.token_used}/{status.token_limit}. Custo estimado: {cost}."
    )
    try:
        await enqueue_outbound(
            session,
            business_slug=business.slug,
            wa_id=business.owner_wa_id,
            message=TextOutbound(body=body),
            dedupe_key=f"budget-alert:{status.period}:{threshold}",
        )
    except WindowClosedError:
        logger.warning(
            "llm_budget_alert_window_closed",
            business_slug=business.slug,
            threshold=threshold,
        )
