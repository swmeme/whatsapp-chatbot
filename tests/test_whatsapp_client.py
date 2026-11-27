from __future__ import annotations

import json

import httpx
import pytest
import respx

from app.services.whatsapp_client import WhatsAppClient, WhatsAppError

BASE_URL = "https://graph.facebook.com"
VERSION = "v23.0"
PHONE_ID = "123456789012345"


@respx.mock
async def test_send_text_posts_expected_payload() -> None:
    route = respx.post(f"{BASE_URL}/{VERSION}/{PHONE_ID}/messages").mock(
        return_value=httpx.Response(200, json={"messages": [{"id": "wamid.out"}]})
    )
    client = WhatsAppClient(base_url=BASE_URL, api_version=VERSION)

    try:
        message_id = await client.send(
            phone_number_id=PHONE_ID,
            access_token="secret-token",
            payload={"messaging_product": "whatsapp", "to": "5511999999999", "type": "text"},
        )
    finally:
        await client.close()

    assert message_id == "wamid.out"
    request = route.calls[0].request
    assert request.headers["authorization"] == "Bearer secret-token"
    assert json.loads(request.content)["to"] == "5511999999999"


@respx.mock
async def test_rate_limit_is_retryable() -> None:
    respx.post(f"{BASE_URL}/{VERSION}/{PHONE_ID}/messages").mock(
        return_value=httpx.Response(
            429,
            json={"error": {"code": 130429, "message": "rate limit"}},
        )
    )
    client = WhatsAppClient(base_url=BASE_URL, api_version=VERSION)

    try:
        with pytest.raises(WhatsAppError) as caught:
            await client.send(phone_number_id=PHONE_ID, access_token="token", payload={})
    finally:
        await client.close()

    assert caught.value.retryable is True
    assert caught.value.code == 130429


@respx.mock
async def test_bad_request_is_not_retryable() -> None:
    respx.post(f"{BASE_URL}/{VERSION}/{PHONE_ID}/messages").mock(
        return_value=httpx.Response(
            400,
            json={"error": {"code": 100, "message": "invalid parameter"}},
        )
    )
    client = WhatsAppClient(base_url=BASE_URL, api_version=VERSION)

    try:
        with pytest.raises(WhatsAppError) as caught:
            await client.send(phone_number_id=PHONE_ID, access_token="token", payload={})
    finally:
        await client.close()

    assert caught.value.retryable is False


@respx.mock
async def test_network_error_is_retryable() -> None:
    respx.post(f"{BASE_URL}/{VERSION}/{PHONE_ID}/messages").mock(
        side_effect=httpx.ConnectError("connection refused")
    )
    client = WhatsAppClient(base_url=BASE_URL, api_version=VERSION)

    try:
        with pytest.raises(WhatsAppError) as caught:
            await client.send(phone_number_id=PHONE_ID, access_token="token", payload={})
    finally:
        await client.close()

    assert caught.value.retryable is True
