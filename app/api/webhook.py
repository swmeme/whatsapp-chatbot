"""WhatsApp Cloud API webhook: verification and idempotent ingestion."""

from __future__ import annotations

import hmac
from typing import Annotated

import structlog
from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.responses import PlainTextResponse
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.db.session import get_session
from app.domain.whatsapp import WhatsAppWebhook, verify_signature
from app.services.business_config import BusinessRegistry
from app.services.webhook_ingest import ingest_webhook

logger = structlog.get_logger(__name__)
router = APIRouter(prefix="/webhooks", tags=["webhooks"])


def get_registry(
    settings: Annotated[Settings, Depends(get_settings)],
) -> BusinessRegistry:
    return BusinessRegistry(settings.business_config_dir)


@router.get("/whatsapp", response_class=PlainTextResponse)
async def verify_webhook(
    request: Request,
    settings: Annotated[Settings, Depends(get_settings)],
) -> Response:
    """Answer Meta's subscription challenge."""

    mode = request.query_params.get("hub.mode")
    token = request.query_params.get("hub.verify_token")
    challenge = request.query_params.get("hub.challenge")

    expected = settings.whatsapp_verify_token
    if expected is None:
        logger.error("webhook_verify_token_not_configured")
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE)

    if mode != "subscribe" or token is None or challenge is None:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST)

    if not secrets_equal(token, expected.get_secret_value()):
        logger.warning("webhook_verification_rejected")
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN)

    return PlainTextResponse(challenge)


@router.post("/whatsapp")
async def receive_webhook(
    request: Request,
    settings: Annotated[Settings, Depends(get_settings)],
    session: Annotated[AsyncSession, Depends(get_session)],
    registry: Annotated[BusinessRegistry, Depends(get_registry)],
) -> dict[str, str]:
    """Validate the signature and persist messages/statuses exactly once."""

    secret = settings.whatsapp_app_secret
    if secret is None:
        logger.error("webhook_app_secret_not_configured")
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE)

    body = await _read_body(request, settings.max_webhook_body_bytes)

    if not verify_signature(
        body,
        request.headers.get("x-hub-signature-256"),
        secret.get_secret_value(),
    ):
        logger.warning("webhook_invalid_signature")
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN)

    try:
        payload = WhatsAppWebhook.model_validate_json(body)
    except ValidationError as exc:
        logger.warning("webhook_invalid_payload", errors=exc.error_count())
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST) from exc

    await ingest_webhook(session, registry, payload, settings)
    return {"status": "ok"}


async def _read_body(request: Request, limit: int) -> bytes:
    content_length = request.headers.get("content-length")
    if content_length is not None:
        try:
            if int(content_length) > limit:
                raise HTTPException(status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE)
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST) from exc

    body = await request.body()
    if len(body) > limit:
        raise HTTPException(status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE)
    return body


def secrets_equal(received: str, expected: str) -> bool:
    return hmac.compare_digest(received, expected)
