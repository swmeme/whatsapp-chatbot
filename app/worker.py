"""Background worker that drains the outbound WhatsApp queue."""

from __future__ import annotations

import asyncio
import contextlib
import signal
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol

import structlog
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings, get_settings
from app.core.logging import configure_logging
from app.db.queue import claim_next, mark_done, mark_failed
from app.db.session import dispose_engines, get_sessionmaker
from app.services.business_config import BusinessRegistry
from app.services.conversations import get_conversation, window_is_open
from app.services.outbox import (
    OUTBOUND_MESSAGE_JOB,
    OutboundJobPayload,
    TextOutbound,
    build_graph_payload,
)
from app.services.whatsapp_client import WhatsAppClient, WhatsAppError

logger = structlog.get_logger(__name__)


class WhatsAppSender(Protocol):
    async def send(
        self,
        *,
        phone_number_id: str,
        access_token: str,
        payload: dict[str, Any],
    ) -> str: ...


class Worker:
    def __init__(
        self,
        *,
        settings: Settings,
        registry: BusinessRegistry,
        session_factory: async_sessionmaker[AsyncSession],
        sender: WhatsAppSender,
        worker_id: str = "worker-1",
    ) -> None:
        self._settings = settings
        self._registry = registry
        self._session_factory = session_factory
        self._sender = sender
        self._worker_id = worker_id

    async def run_once(self) -> bool:
        """Claim and process at most one job. Returns False when the queue is empty."""

        async with self._session_factory() as session:
            job = await claim_next(
                session,
                worker_id=self._worker_id,
                kinds=(OUTBOUND_MESSAGE_JOB,),
                lock_timeout=timedelta(seconds=self._settings.worker_lock_timeout_seconds),
            )
            if job is None:
                return False

            try:
                await self._handle(session, job)
            except Exception:
                logger.exception("worker_job_crashed", job_id=job.id)
                await mark_failed(
                    session,
                    job,
                    error="unexpected worker error",
                    retry_in=self._retry_delay(job),
                )
            return True

    async def run_forever(self, stop: asyncio.Event) -> None:
        logger.info("worker_started", worker_id=self._worker_id)
        while not stop.is_set():
            try:
                processed = await self.run_once()
            except Exception:
                logger.exception("worker_loop_error")
                processed = False

            if not processed:
                try:
                    await asyncio.wait_for(
                        stop.wait(),
                        timeout=self._settings.worker_poll_interval_seconds,
                    )
                except TimeoutError:
                    continue

    async def _handle(self, session: AsyncSession, job: Any) -> None:
        try:
            business = self._registry.get(job.business_slug)
        except Exception:
            await mark_failed(session, job, error="unknown_business")
            logger.error("worker_unknown_business", job_id=job.id, business_slug=job.business_slug)
            return

        try:
            payload = OutboundJobPayload.model_validate(job.payload)
        except ValidationError:
            await mark_failed(session, job, error="invalid_outbound_payload")
            logger.error("worker_invalid_payload", job_id=job.id)
            return

        if isinstance(payload.message, TextOutbound):
            conversation = await get_conversation(
                session,
                business_slug=job.business_slug,
                wa_id=payload.wa_id,
            )
            if not window_is_open(
                conversation.last_inbound_at if conversation else None,
                now=datetime.now(UTC),
                hours=self._settings.conversation_window_hours,
            ):
                await mark_failed(session, job, error="window_closed")
                logger.warning(
                    "worker_window_closed", job_id=job.id, business_slug=job.business_slug
                )
                return

        token = self._settings.whatsapp_access_token
        if token is None:
            await mark_failed(session, job, error="whatsapp_access_token_missing")
            logger.error("worker_missing_access_token", job_id=job.id)
            return

        body = build_graph_payload(payload)
        try:
            message_id = await self._sender.send(
                phone_number_id=business.phone_number_id,
                access_token=token.get_secret_value(),
                payload=body,
            )
        except WhatsAppError as exc:
            retryable = exc.retryable and job.attempts < self._settings.worker_max_attempts
            await mark_failed(
                session,
                job,
                error=f"whatsapp_error:{exc.status_code}:{exc.code}",
                retry_in=self._retry_delay(job) if retryable else None,
            )
            logger.warning(
                "worker_send_failed",
                job_id=job.id,
                business_slug=job.business_slug,
                attempts=job.attempts,
                retryable=retryable,
            )
            return
        except Exception:
            retryable = job.attempts < self._settings.worker_max_attempts
            await mark_failed(
                session,
                job,
                error="unexpected_send_error",
                retry_in=self._retry_delay(job) if retryable else None,
            )
            logger.exception("worker_send_crashed", job_id=job.id)
            return

        await mark_done(session, job)
        logger.info(
            "worker_message_sent",
            job_id=job.id,
            business_slug=job.business_slug,
            provider_message_id=message_id,
        )

    def _retry_delay(self, job: Any) -> timedelta:
        exponent = max(job.attempts - 1, 0)
        seconds = min(self._settings.worker_backoff_seconds * (2**exponent), 3600.0)
        return timedelta(seconds=seconds)


async def main() -> None:
    settings = get_settings()
    configure_logging(level=settings.log_level, json_logs=settings.log_json)

    sender = WhatsAppClient(
        base_url=settings.whatsapp_graph_base_url,
        api_version=settings.whatsapp_api_version,
        timeout_seconds=settings.whatsapp_timeout_seconds,
    )
    worker = Worker(
        settings=settings,
        registry=BusinessRegistry(settings.business_config_dir),
        session_factory=get_sessionmaker(settings),
        sender=sender,
    )

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        with contextlib.suppress(NotImplementedError, RuntimeError):
            loop.add_signal_handler(sig, stop.set)

    try:
        await worker.run_forever(stop)
    finally:
        await sender.close()
        await dispose_engines()
        logger.info("worker_stopped")


if __name__ == "__main__":
    asyncio.run(main())
