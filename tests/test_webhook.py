from __future__ import annotations

import json
from collections.abc import Callable

from httpx import AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from tests.conftest import (
    VERIFY_TOKEN,
    make_payload,
    make_status_payload,
    post_json,
)

from app.db.models import Conversation, Job, Message, WebhookEvent


async def _counts(
    factory: async_sessionmaker[AsyncSession],
) -> tuple[int, int]:
    async with factory() as session:
        events = await session.scalar(select(func.count()).select_from(WebhookEvent))
        jobs = await session.scalar(select(func.count()).select_from(Job))
    return int(events or 0), int(jobs or 0)


async def test_verification_challenge(api: AsyncClient) -> None:
    response = await api.get(
        "/webhooks/whatsapp",
        params={
            "hub.mode": "subscribe",
            "hub.verify_token": VERIFY_TOKEN,
            "hub.challenge": "challenge-123",
        },
    )

    assert response.status_code == 200
    assert response.text == "challenge-123"


async def test_verification_rejects_wrong_token(api: AsyncClient) -> None:
    response = await api.get(
        "/webhooks/whatsapp",
        params={
            "hub.mode": "subscribe",
            "hub.verify_token": "wrong",
            "hub.challenge": "challenge-123",
        },
    )

    assert response.status_code == 403


async def test_message_is_stored_and_queued(
    api: AsyncClient,
    sign: Callable[[bytes], str],
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    response = await post_json(api, make_payload(), sign)

    assert response.status_code == 200
    events, jobs = await _counts(session_factory)
    assert (events, jobs) == (1, 1)

    async with session_factory() as session:
        event = await session.scalar(select(WebhookEvent))
        job = await session.scalar(select(Job))
    assert event is not None
    assert event.event_key == "message:wamid.1"
    assert event.business_slug == "barbearia-do-joao"
    assert event.outcome == "queued"
    assert job is not None
    assert job.dedupe_key == "job:message:wamid.1"
    assert job.kind == "inbound_message"
    assert job.status == "pending"
    assert job.payload["message"]["text"]["body"] == "Olá"

    async with session_factory() as session:
        conversation = await session.scalar(select(Conversation))
    assert conversation is not None
    assert conversation.business_slug == "barbearia-do-joao"
    assert conversation.wa_id == "5511999999999"
    assert conversation.customer_name == "Ana"
    assert conversation.last_inbound_at is not None

    async with session_factory() as session:
        message = await session.scalar(select(Message))
    assert message is not None
    assert message.direction == "inbound"
    assert message.content == "Olá"


async def test_duplicate_delivery_is_ignored(
    api: AsyncClient,
    sign: Callable[[bytes], str],
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    first = await post_json(api, make_payload(), sign)
    second = await post_json(api, make_payload(), sign)

    assert first.status_code == 200
    assert second.status_code == 200
    assert await _counts(session_factory) == (1, 1)


async def test_invalid_signature_is_rejected(
    api: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    body = json.dumps(make_payload()).encode()
    response = await api.post(
        "/webhooks/whatsapp",
        content=body,
        headers={
            "content-type": "application/json",
            "x-hub-signature-256": "sha256=deadbeef",
        },
    )

    assert response.status_code == 403
    assert await _counts(session_factory) == (0, 0)


async def test_missing_signature_is_rejected(
    api: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    response = await api.post("/webhooks/whatsapp", json=make_payload())

    assert response.status_code == 403
    assert await _counts(session_factory) == (0, 0)


async def test_unknown_phone_number_is_recorded_but_not_queued(
    api: AsyncClient,
    sign: Callable[[bytes], str],
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    response = await post_json(api, make_payload(phone_number_id="999999999999999"), sign)

    assert response.status_code == 200
    events, jobs = await _counts(session_factory)
    assert (events, jobs) == (1, 0)

    async with session_factory() as session:
        event = await session.scalar(select(WebhookEvent))
    assert event is not None
    assert event.business_slug is None
    assert event.outcome == "unrouted"


async def test_status_is_recorded_without_job(
    api: AsyncClient,
    sign: Callable[[bytes], str],
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    response = await post_json(api, make_status_payload(), sign)

    assert response.status_code == 200
    events, jobs = await _counts(session_factory)
    assert (events, jobs) == (1, 0)

    async with session_factory() as session:
        event = await session.scalar(select(WebhookEvent))
    assert event is not None
    assert event.event_type == "status"
    assert event.outcome == "ignored"

    async with session_factory() as session:
        assert await session.scalar(select(Conversation)) is None


async def test_malformed_json_is_rejected(
    api: AsyncClient,
    sign: Callable[[bytes], str],
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    body = b"{not json"
    response = await api.post(
        "/webhooks/whatsapp",
        content=body,
        headers={
            "content-type": "application/json",
            "x-hub-signature-256": sign(body),
        },
    )

    assert response.status_code == 400
    assert await _counts(session_factory) == (0, 0)


async def test_rate_limit_stops_queueing(
    api: AsyncClient,
    sign: Callable[[bytes], str],
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    for index in range(3):
        response = await post_json(api, make_payload(message_id=f"wamid.rate.{index}"), sign)
        assert response.status_code == 200

    events, jobs = await _counts(session_factory)
    assert events == 3
    assert jobs == 2

    async with session_factory() as session:
        limited = await session.scalar(
            select(WebhookEvent).where(WebhookEvent.outcome == "rate_limited")
        )
    assert limited is not None
    assert limited.event_type == "message"


async def test_unconfigured_secret_fails_closed(
    api: AsyncClient,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    from app.core.config import Settings, get_settings
    from app.main import app as fastapi_app

    fastapi_app.dependency_overrides[get_settings] = lambda: Settings(
        _env_file=None,
        app_env="test",
        whatsapp_app_secret=None,
        whatsapp_verify_token=None,
    )

    response = await api.post("/webhooks/whatsapp", json=make_payload())

    assert response.status_code == 503
    assert await _counts(session_factory) == (0, 0)


async def test_empty_entry_is_accepted(
    api: AsyncClient,
    sign: Callable[[bytes], str],
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    payload = {"object": "whatsapp_business_account", "entry": []}
    response = await post_json(api, payload, sign)

    assert response.status_code == 200
    assert await _counts(session_factory) == (0, 0)
