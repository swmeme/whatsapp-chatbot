"""HTTP client for the official WhatsApp Cloud API."""

from __future__ import annotations

from typing import Any

import httpx
import structlog

logger = structlog.get_logger(__name__)

RETRYABLE_STATUS = {429, 500, 502, 503, 504}
RETRYABLE_CODES = {130429, 131048, 131056, 131057}


class WhatsAppError(Exception):
    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        code: int | None = None,
        retryable: bool = False,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.retryable = retryable


class WhatsAppClient:
    def __init__(
        self,
        *,
        base_url: str,
        api_version: str,
        timeout_seconds: float = 15.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._api_version = api_version
        self._client = httpx.AsyncClient(
            timeout=timeout_seconds,
            transport=transport,
            headers={"accept": "application/json"},
        )

    async def close(self) -> None:
        await self._client.aclose()

    async def send(
        self,
        *,
        phone_number_id: str,
        access_token: str,
        payload: dict[str, Any],
    ) -> str:
        url = f"{self._base_url}/{self._api_version}/{phone_number_id}/messages"
        try:
            response = await self._client.post(
                url,
                json=payload,
                headers={"authorization": f"Bearer {access_token}"},
            )
        except httpx.TransportError as exc:
            raise WhatsAppError("network error calling WhatsApp", retryable=True) from exc

        if response.status_code >= 400:
            code, detail = _extract_error(response)
            retryable = response.status_code in RETRYABLE_STATUS or code in RETRYABLE_CODES
            logger.warning(
                "whatsapp_send_failed",
                status_code=response.status_code,
                error_code=code,
                retryable=retryable,
            )
            raise WhatsAppError(
                detail,
                status_code=response.status_code,
                code=code,
                retryable=retryable,
            )

        try:
            data = response.json()
            message_id = data["messages"][0]["id"]
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            raise WhatsAppError("unexpected WhatsApp response", retryable=True) from exc

        logger.info("whatsapp_message_accepted", message_id=message_id)
        return str(message_id)


def _extract_error(response: httpx.Response) -> tuple[int | None, str]:
    try:
        error = response.json().get("error", {})
    except ValueError:
        return None, response.text[:200]

    code = error.get("code")
    detail = error.get("message") or "WhatsApp request failed"
    return (int(code) if isinstance(code, int) else None), str(detail)[:500]
