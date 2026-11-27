"""Validation of the WhatsApp Cloud API webhook payload."""

from __future__ import annotations

import hashlib
import hmac
from datetime import UTC, datetime

from pydantic import BaseModel, ConfigDict, Field


class TextContent(BaseModel):
    model_config = ConfigDict(extra="allow")

    body: str


class InboundMessage(BaseModel):
    model_config = ConfigDict(extra="allow", populate_by_name=True)

    id: str
    from_: str = Field(alias="from")
    timestamp: str
    type: str
    text: TextContent | None = None


class MessageStatus(BaseModel):
    model_config = ConfigDict(extra="allow")

    id: str
    status: str
    timestamp: str
    recipient_id: str


class ContactProfile(BaseModel):
    model_config = ConfigDict(extra="allow")

    name: str | None = None


class Contact(BaseModel):
    model_config = ConfigDict(extra="allow")

    wa_id: str
    profile: ContactProfile | None = None


class Metadata(BaseModel):
    model_config = ConfigDict(extra="allow")

    phone_number_id: str


class ChangeValue(BaseModel):
    model_config = ConfigDict(extra="allow")

    metadata: Metadata
    messages: list[InboundMessage] = Field(default_factory=list)
    statuses: list[MessageStatus] = Field(default_factory=list)
    contacts: list[Contact] = Field(default_factory=list)


class Change(BaseModel):
    model_config = ConfigDict(extra="allow")

    field: str
    value: ChangeValue


class Entry(BaseModel):
    model_config = ConfigDict(extra="allow")

    id: str
    changes: list[Change] = Field(default_factory=list)


class WhatsAppWebhook(BaseModel):
    model_config = ConfigDict(extra="allow")

    object: str
    entry: list[Entry] = Field(default_factory=list)


def verify_signature(body: bytes, signature: str | None, app_secret: str) -> bool:
    """Validate the ``X-Hub-Signature-256`` header using HMAC-SHA256."""

    if not signature or not signature.startswith("sha256="):
        return False
    expected = hmac.new(app_secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature.removeprefix("sha256="))


def parse_timestamp(value: str) -> datetime:
    """Parse Meta's Unix timestamp in seconds, falling back to now on bad input."""

    try:
        return datetime.fromtimestamp(int(value), tz=UTC)
    except (TypeError, ValueError, OverflowError, OSError):
        return datetime.now(UTC)
