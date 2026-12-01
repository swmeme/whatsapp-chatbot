"""Marketing consent and opt-out commands."""

from __future__ import annotations

import unicodedata
from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Conversation

OPT_OUT_COMMANDS = {
    "parar mensagens",
    "parar de receber",
    "parar de receber mensagens",
    "nao quero receber",
    "nao quero mais receber",
    "nao quero receber mensagens",
    "sair da lista",
    "cancelar mensagens",
    "/optout",
    "/opt-out",
}
OPT_IN_COMMANDS = {
    "voltar a receber",
    "quero receber",
    "quero receber mensagens",
    "/optin",
    "/opt-in",
}


def _normalize(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text.strip().lower())
    without_accents = "".join(char for char in decomposed if not unicodedata.combining(char))
    return " ".join(without_accents.split())


def consent_command(text: str) -> str | None:
    normalized = _normalize(text)
    if normalized in OPT_OUT_COMMANDS:
        return "opt_out"
    if normalized in OPT_IN_COMMANDS:
        return "opt_in"
    return None


async def set_marketing_opt_out(
    session: AsyncSession,
    conversation: Conversation,
    *,
    opted_out: bool,
    now: datetime,
) -> None:
    conversation.marketing_opt_out_at = now if opted_out else None
    await session.flush()
