from __future__ import annotations

from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.domain.business import BusinessConfig
from app.services.consent import consent_command
from app.services.conversations import touch_inbound

TZ = ZoneInfo("America/Sao_Paulo")
WA_ID = "5511999999999"


def test_consent_commands_are_normalized() -> None:
    assert consent_command("  Parar   mensagens ") == "opt_out"
    assert consent_command("NÃO QUERO RECEBER") == "opt_out"
    assert consent_command("/opt-out") == "opt_out"
    assert consent_command("quero receber") == "opt_in"
    assert consent_command("quero agendar") is None


async def test_marketing_opt_out_can_be_set_and_cleared(
    session_factory: async_sessionmaker[AsyncSession],
    business: BusinessConfig,
) -> None:
    from app.services.consent import set_marketing_opt_out

    async with session_factory() as session:
        conversation = await touch_inbound(
            session,
            business_slug=business.slug,
            wa_id=WA_ID,
            occurred_at=datetime.now(UTC),
        )
        await set_marketing_opt_out(
            session,
            conversation,
            opted_out=True,
            now=datetime(2026, 12, 1, 12, 0, tzinfo=TZ),
        )
        await session.commit()

    assert conversation.marketing_opt_out_at is not None

    async with session_factory() as session:
        conversation = await touch_inbound(
            session,
            business_slug=business.slug,
            wa_id=WA_ID,
            occurred_at=datetime.now(UTC),
        )
        await set_marketing_opt_out(
            session,
            conversation,
            opted_out=False,
            now=datetime.now(UTC),
        )
        await session.commit()

    assert conversation.marketing_opt_out_at is None
