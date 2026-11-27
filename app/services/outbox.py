"""Outbound WhatsApp messages: payload models and queue enqueueing."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Job
from app.db.queue import enqueue
from app.services.conversations import get_conversation, window_is_open

OUTBOUND_MESSAGE_JOB = "outbound_message"


class WindowClosedError(Exception):
    """Raised when a free-form reply is attempted outside the 24-hour window."""


class TextOutbound(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: Literal["text"] = "text"
    body: str = Field(min_length=1, max_length=4096)
    preview_url: bool = False


class TemplateOutbound(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: Literal["template"] = "template"
    name: str = Field(min_length=1, max_length=512)
    language: str = Field(default="pt_BR", min_length=2, max_length=35)
    components: list[dict[str, Any]] = Field(default_factory=list)


OutboundMessage = Annotated[TextOutbound | TemplateOutbound, Field(discriminator="type")]


class OutboundJobPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    wa_id: str = Field(min_length=8, max_length=20)
    message: OutboundMessage


def build_graph_payload(payload: OutboundJobPayload) -> dict[str, Any]:
    """Convert the internal payload into the Cloud API request body."""

    message = payload.message
    if isinstance(message, TextOutbound):
        return {
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "to": payload.wa_id,
            "type": "text",
            "text": {
                "body": message.body,
                "preview_url": message.preview_url,
            },
        }

    return {
        "messaging_product": "whatsapp",
        "recipient_type": "individual",
        "to": payload.wa_id,
        "type": "template",
        "template": {
            "name": message.name,
            "language": {"code": message.language},
            "components": message.components,
        },
    }


async def enqueue_outbound(
    session: AsyncSession,
    *,
    business_slug: str,
    wa_id: str,
    message: TextOutbound | TemplateOutbound,
    dedupe_key: str,
    now: datetime | None = None,
    window_hours: int = 24,
) -> Job | None:
    """Queue an outbound message, enforcing the 24-hour window for free text."""

    if isinstance(message, TextOutbound):
        conversation = await get_conversation(
            session,
            business_slug=business_slug,
            wa_id=wa_id,
        )
        if not window_is_open(
            conversation.last_inbound_at if conversation else None,
            now=now or datetime.now(UTC),
            hours=window_hours,
        ):
            raise WindowClosedError(
                "free-form messages are only allowed within 24 hours of the last customer message"
            )

    payload = OutboundJobPayload(wa_id=wa_id, message=message)
    return await enqueue(
        session,
        dedupe_key=f"outbound:{dedupe_key}",
        business_slug=business_slug,
        kind=OUTBOUND_MESSAGE_JOB,
        payload=payload.model_dump(mode="json"),
    )
