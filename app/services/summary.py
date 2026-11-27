"""Conversation summaries generated when the window gets long."""

from __future__ import annotations

from datetime import datetime

import structlog
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.llm import LLMClient, LLMError
from app.core.config import Settings
from app.db.models import Conversation, Message
from app.domain.business import BusinessConfig
from app.services.budget import BudgetExceeded, ensure_budget, record_usage
from app.services.messages import load_history

logger = structlog.get_logger(__name__)

SUMMARY_PROMPT = (
    "Resuma a conversa abaixo em no máximo 5 linhas, em português do Brasil. "
    "Guarde apenas fatos úteis para continuar o atendimento: serviços de interesse, "
    "agendamentos, preferências e pendências. Não invente nada e não inclua dados "
    "sensíveis desnecessários."
)


async def maybe_update_summary(
    session: AsyncSession,
    llm: LLMClient,
    settings: Settings,
    business: BusinessConfig,
    conversation: Conversation,
    now: datetime,
) -> None:
    if settings.summary_min_messages <= 0:
        return

    statement = (
        select(func.count())
        .select_from(Message)
        .where(
            Message.conversation_id == conversation.id,
            Message.role.in_(("user", "assistant")),
        )
    )
    if conversation.summary_updated_at is not None:
        statement = statement.where(Message.created_at > conversation.summary_updated_at)
    count = int(await session.scalar(statement) or 0)
    if count < settings.summary_min_messages:
        return

    history = await load_history(
        session,
        business_slug=business.slug,
        conversation_id=conversation.id,
        limit=settings.summary_window_messages,
    )
    if not history:
        return
    transcript = "\n".join(f"{item.role}: {item.content}" for item in history)

    try:
        await ensure_budget(
            session,
            settings,
            business_slug=business.slug,
            now=now,
        )
        response = await llm.complete(
            messages=[
                {"role": "system", "content": SUMMARY_PROMPT},
                {"role": "user", "content": transcript},
            ],
            tools=[],
        )
    except (BudgetExceeded, LLMError):
        logger.warning("conversation_summary_skipped", business_slug=business.slug)
        return

    await record_usage(
        session,
        settings,
        business,
        conversation_id=conversation.id,
        usage=response.usage,
        now=now,
    )
    content = (response.content or "").strip()
    if not content:
        return

    conversation.summary = content[:4000]
    conversation.summary_updated_at = now
    await session.flush()
    logger.info(
        "conversation_summarized",
        business_slug=business.slug,
        conversation_id=conversation.id,
        messages=len(history),
    )
