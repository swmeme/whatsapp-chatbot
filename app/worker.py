"""Background worker: inbound messages through the agent, outbound through Meta."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import signal
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol

import structlog
from dotenv import load_dotenv
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent.agent import Agent
from app.agent.llm import LLMClient, LLMError, build_llm
from app.core.config import Settings, get_settings
from app.core.logging import configure_logging
from app.db.models import Conversation, Job
from app.db.queue import claim_next, mark_done, mark_failed
from app.db.session import dispose_engines, get_sessionmaker
from app.domain.business import BusinessConfig
from app.domain.calendar import CalendarError, CalendarGateway
from app.domain.whatsapp import InboundMessage, parse_timestamp
from app.services.appointments import CALENDAR_CLEANUP_JOB
from app.services.budget import BudgetExceeded
from app.services.business_config import BusinessRegistry
from app.services.consent import consent_command, set_marketing_opt_out
from app.services.conversations import (
    BOT_STATE,
    HUMAN_STATE,
    get_conversation,
    touch_inbound,
    window_is_open,
)
from app.services.google_calendar import build_google_calendar
from app.services.lgpd import (
    delete_customer_data,
    export_customer_data,
    lgpd_command,
    purge_expired_data,
)
from app.services.messages import record_outbound
from app.services.outbox import (
    OUTBOUND_MESSAGE_JOB,
    OutboundJobPayload,
    TemplateOutbound,
    TextOutbound,
    WindowClosedError,
    build_graph_payload,
    enqueue_outbound,
)
from app.services.reminders import send_due_reminders
from app.services.webhook_ingest import INBOUND_MESSAGE_JOB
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
        llm: LLMClient | None = None,
        calendar: CalendarGateway | None = None,
        worker_id: str = "worker-1",
    ) -> None:
        self._settings = settings
        self._registry = registry
        self._session_factory = session_factory
        self._sender = sender
        self._llm = llm
        self._calendar = calendar
        self._worker_id = worker_id
        self._last_purge: datetime | None = None
        self._last_reminder_poll: datetime | None = None

    async def run_once(self) -> bool:
        """Process at most one job, prioritizing outbound replies."""

        for kind in (OUTBOUND_MESSAGE_JOB, INBOUND_MESSAGE_JOB, CALENDAR_CLEANUP_JOB):
            async with self._session_factory() as session:
                job = await claim_next(
                    session,
                    worker_id=self._worker_id,
                    kinds=(kind,),
                    lock_timeout=timedelta(seconds=self._settings.worker_lock_timeout_seconds),
                )
                if job is None:
                    continue

                try:
                    if job.kind == OUTBOUND_MESSAGE_JOB:
                        await self._handle_outbound(session, job)
                    elif job.kind == INBOUND_MESSAGE_JOB:
                        await self._handle_inbound(session, job)
                    else:
                        await self._handle_calendar_cleanup(session, job)
                except Exception:
                    logger.exception("worker_job_crashed", job_id=job.id, kind=job.kind)
                    await mark_failed(
                        session,
                        job,
                        error="unexpected worker error",
                        retry_in=self._retry_delay(job),
                    )
                return True
        return False

    async def run_forever(self, stop: asyncio.Event) -> None:
        logger.info("worker_started", worker_id=self._worker_id)
        while not stop.is_set():
            await self._maybe_purge()
            await self._maybe_send_reminders()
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

    async def _handle_calendar_cleanup(self, session: AsyncSession, job: Job) -> None:
        calendar_id = job.payload.get("calendar_id")
        event_id = job.payload.get("event_id")
        if not isinstance(calendar_id, str) or not isinstance(event_id, str):
            await mark_failed(session, job, error="invalid_calendar_cleanup_payload")
            logger.error("worker_invalid_calendar_cleanup", job_id=job.id)
            return

        if self._calendar is None:
            retryable = job.attempts < self._settings.worker_max_attempts
            await mark_failed(
                session,
                job,
                error="calendar_not_configured",
                retry_in=self._retry_delay(job) if retryable else None,
            )
            logger.warning("worker_calendar_cleanup_no_client", job_id=job.id)
            return

        try:
            await self._calendar.delete_event(
                calendar_id=calendar_id,
                event_id=event_id,
            )
        except CalendarError as exc:
            retryable = exc.retryable and job.attempts < self._settings.worker_max_attempts
            await mark_failed(
                session,
                job,
                error=f"calendar_cleanup_error:{exc.status_code}",
                retry_in=self._retry_delay(job) if retryable else None,
            )
            logger.warning(
                "worker_calendar_cleanup_failed",
                job_id=job.id,
                retryable=retryable,
            )
            return

        await mark_done(session, job)
        logger.info(
            "worker_calendar_cleanup_done",
            job_id=job.id,
            business_slug=job.business_slug,
        )

    async def _handle_outbound(self, session: AsyncSession, job: Job) -> None:
        business = self._business(job)
        if business is None:
            await mark_failed(session, job, error="unknown_business")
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
                    "worker_window_closed",
                    job_id=job.id,
                    business_slug=job.business_slug,
                )
                return

        token = self._token_for(business)
        if token is None:
            await mark_failed(session, job, error="whatsapp_access_token_missing")
            logger.error("worker_missing_access_token", job_id=job.id)
            return

        body = build_graph_payload(payload)
        try:
            message_id = await self._sender.send(
                phone_number_id=business.phone_number_id,
                access_token=token,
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

        if isinstance(payload.message, TextOutbound):
            try:
                await record_outbound(
                    session,
                    business_slug=job.business_slug,
                    wa_id=payload.wa_id,
                    wa_message_id=message_id,
                    content=payload.message.body,
                )
            except Exception:
                logger.exception("worker_history_store_failed", job_id=job.id)

        await mark_done(session, job)
        logger.info(
            "worker_message_sent",
            job_id=job.id,
            business_slug=job.business_slug,
            provider_message_id=message_id,
        )

    async def _handle_inbound(self, session: AsyncSession, job: Job) -> None:
        business = self._business(job)
        if business is None:
            await mark_failed(session, job, error="unknown_business")
            return

        try:
            message = InboundMessage.model_validate(job.payload.get("message", {}))
        except (ValidationError, AttributeError):
            await mark_failed(session, job, error="invalid_inbound_payload")
            logger.error("worker_invalid_inbound", job_id=job.id)
            return

        conversation = await get_conversation(
            session,
            business_slug=job.business_slug,
            wa_id=message.from_,
        )
        if conversation is None:
            conversation = await touch_inbound(
                session,
                business_slug=job.business_slug,
                wa_id=message.from_,
                occurred_at=parse_timestamp(message.timestamp),
            )

        text = _message_text(message)
        if message.from_ == business.owner_wa_id:
            await self._handle_owner_inbound(
                session,
                business,
                conversation,
                job,
                message,
                text,
            )
            return

        if text is not None:
            command = lgpd_command(text)
            if command == "delete":
                await self._lgpd_delete(session, business, job, message)
                return
            if command == "export":
                await self._lgpd_export(session, business, job, message)
                return

            consent = consent_command(text)
            if consent is not None:
                await set_marketing_opt_out(
                    session,
                    conversation,
                    opted_out=consent == "opt_out",
                    now=datetime.now(UTC),
                )
                confirmation = (
                    "Pronto. Você não receberá mais mensagens de reativação. "
                    "Se mudar de ideia, é só pedir."
                    if consent == "opt_out"
                    else "Pronto. Você voltou a receber mensagens de reativação."
                )
                await self._send_direct(business, message.from_, confirmation)
                await mark_done(session, job)
                logger.info(
                    "worker_marketing_consent",
                    job_id=job.id,
                    business_slug=business.slug,
                    consent=consent,
                )
                return

        if conversation.state != BOT_STATE:
            await mark_done(session, job)
            logger.info(
                "worker_inbound_ignored_state",
                job_id=job.id,
                business_slug=job.business_slug,
                state=conversation.state,
            )
            return

        if text is None:
            await self._handoff(
                session,
                business,
                conversation,
                job,
                message,
                reason="tipo de mensagem não suportado",
            )
            return

        if self._llm is None:
            await mark_failed(session, job, error="llm_not_configured")
            logger.error("worker_missing_llm", job_id=job.id)
            return

        agent = Agent(llm=self._llm, settings=self._settings)
        try:
            result = await agent.run(
                session=session,
                calendar=self._calendar,
                business=business,
                conversation=conversation,
                wa_id=message.from_,
                user_text=text,
            )
        except BudgetExceeded:
            await self._handoff(
                session,
                business,
                conversation,
                job,
                message,
                reason="limite diário de custo/tokens atingido",
            )
            return
        except LLMError as exc:
            retryable = exc.retryable and job.attempts < self._settings.worker_max_attempts
            await mark_failed(
                session,
                job,
                error="llm_error",
                retry_in=self._retry_delay(job) if retryable else None,
            )
            logger.warning(
                "worker_llm_error",
                job_id=job.id,
                business_slug=job.business_slug,
                retryable=retryable,
            )
            return

        if result.handoff_reason is not None:
            await self._handoff(
                session,
                business,
                conversation,
                job,
                message,
                reason=result.handoff_reason,
            )
            return

        if result.reply:
            try:
                await enqueue_outbound(
                    session,
                    business_slug=job.business_slug,
                    wa_id=message.from_,
                    message=TextOutbound(body=result.reply),
                    dedupe_key=f"reply:{message.id}",
                )
            except WindowClosedError:
                await mark_failed(session, job, error="window_closed")
                logger.warning(
                    "worker_reply_window_closed",
                    job_id=job.id,
                    business_slug=job.business_slug,
                )
                return

        await mark_done(session, job)
        logger.info(
            "worker_inbound_processed",
            job_id=job.id,
            business_slug=job.business_slug,
            handoff=False,
        )

    async def _handle_owner_inbound(
        self,
        session: AsyncSession,
        business: BusinessConfig,
        conversation: Conversation,
        job: Job,
        message: InboundMessage,
        text: str | None,
    ) -> None:
        if text is None:
            await self._send_direct(
                business,
                message.from_,
                "Por enquanto, só consigo ler mensagens de texto por aqui.",
            )
            await mark_done(session, job)
            return

        if self._llm is None:
            await mark_failed(session, job, error="llm_not_configured")
            logger.error("worker_missing_llm_owner", job_id=job.id)
            return

        agent = Agent(llm=self._llm, settings=self._settings)
        try:
            result = await agent.run(
                session=session,
                calendar=self._calendar,
                business=business,
                conversation=conversation,
                wa_id=message.from_,
                user_text=text,
                role="owner",
            )
        except BudgetExceeded:
            await self._send_direct(
                business,
                message.from_,
                "O limite diário de LLM foi atingido. Tente novamente mais tarde.",
            )
            await mark_done(session, job)
            return
        except LLMError as exc:
            retryable = exc.retryable and job.attempts < self._settings.worker_max_attempts
            await mark_failed(
                session,
                job,
                error="llm_error",
                retry_in=self._retry_delay(job) if retryable else None,
            )
            logger.warning(
                "worker_llm_error_owner",
                job_id=job.id,
                business_slug=job.business_slug,
                retryable=retryable,
            )
            return

        if result.reply:
            try:
                await enqueue_outbound(
                    session,
                    business_slug=business.slug,
                    wa_id=message.from_,
                    message=TextOutbound(body=result.reply),
                    dedupe_key=f"owner-reply:{message.id}",
                )
            except WindowClosedError:
                await mark_failed(session, job, error="window_closed")
                return
        elif result.handoff_reason:
            await self._send_direct(
                business,
                message.from_,
                "Não consegui concluir essa operação. Tente de novo ou use o painel.",
            )

        await mark_done(session, job)
        logger.info(
            "worker_owner_processed",
            job_id=job.id,
            business_slug=business.slug,
        )

    async def _handoff(
        self,
        session: AsyncSession,
        business: BusinessConfig,
        conversation: Conversation,
        job: Job,
        message: InboundMessage,
        *,
        reason: str,
    ) -> None:
        conversation.state = HUMAN_STATE
        try:
            await enqueue_outbound(
                session,
                business_slug=business.slug,
                wa_id=message.from_,
                message=TextOutbound(body=business.handoff_message),
                dedupe_key=f"handoff:{message.id}",
            )
        except WindowClosedError:
            logger.warning(
                "worker_handoff_window_closed",
                job_id=job.id,
                business_slug=business.slug,
            )

        await self._owner_alert(session, business, conversation, message, reason)
        await mark_done(session, job)
        logger.info(
            "worker_handoff",
            job_id=job.id,
            business_slug=business.slug,
        )

    async def _owner_alert(
        self,
        session: AsyncSession,
        business: BusinessConfig,
        conversation: Conversation,
        message: InboundMessage,
        reason: str,
    ) -> None:
        customer_name = conversation.customer_name or "Cliente"
        if business.owner_alert_template:
            template = TemplateOutbound(
                name=business.owner_alert_template,
                language="pt_BR",
                components=[
                    {
                        "type": "body",
                        "parameters": [
                            {"type": "text", "text": business.display_name},
                            {"type": "text", "text": customer_name},
                            {"type": "text", "text": reason[:500]},
                            {"type": "text", "text": message.from_},
                        ],
                    }
                ],
            )
            try:
                await enqueue_outbound(
                    session,
                    business_slug=business.slug,
                    wa_id=business.owner_wa_id,
                    message=template,
                    dedupe_key=f"owner-alert:{message.id}",
                )
            except Exception:
                logger.exception("worker_owner_alert_failed", business_slug=business.slug)
            return

        body = (
            f"Atendimento humano necessário na {business.display_name}. "
            f"Cliente: {customer_name}. Motivo: {reason}. WhatsApp: {message.from_}."
        )
        try:
            await enqueue_outbound(
                session,
                business_slug=business.slug,
                wa_id=business.owner_wa_id,
                message=TextOutbound(body=body),
                dedupe_key=f"owner-alert:{message.id}",
            )
        except WindowClosedError:
            logger.warning(
                "worker_owner_alert_without_template",
                business_slug=business.slug,
            )

    def _business(self, job: Job) -> BusinessConfig | None:
        try:
            return self._registry.get(job.business_slug)
        except Exception:
            logger.error(
                "worker_unknown_business",
                job_id=job.id,
                business_slug=job.business_slug,
            )
            return None

    def _token_for(self, business: BusinessConfig) -> str | None:
        env_name = business.whatsapp_token_env
        if env_name == "WHATSAPP_ACCESS_TOKEN" and self._settings.whatsapp_access_token:
            value = self._settings.whatsapp_access_token.get_secret_value().strip()
            return value or None
        value = os.environ.get(env_name, "").strip()
        return value or None

    async def _maybe_purge(self) -> None:
        now = datetime.now(UTC)
        if self._last_purge is not None and now - self._last_purge < timedelta(
            hours=self._settings.retention_interval_hours
        ):
            return
        try:
            async with self._session_factory() as session:
                result = await purge_expired_data(session, self._settings, now=now)
                await session.commit()
        except Exception:
            logger.exception("worker_retention_failed")
            return
        self._last_purge = now
        logger.info("worker_retention", **result)

    async def _maybe_send_reminders(self) -> None:
        now = datetime.now(UTC)
        if self._last_reminder_poll is not None and now - self._last_reminder_poll < timedelta(
            seconds=self._settings.reminder_poll_interval_seconds
        ):
            return
        try:
            async with self._session_factory() as session:
                result = await send_due_reminders(session, self._registry, now=now)
                await session.commit()
        except Exception:
            logger.exception("worker_reminders_failed")
            return
        self._last_reminder_poll = now
        logger.info(
            "worker_reminders",
            day_before=result.day_before,
            thirty_minutes=result.thirty_minutes,
            window_closed=result.window_closed,
        )

    async def _lgpd_delete(
        self,
        session: AsyncSession,
        business: BusinessConfig,
        job: Job,
        message: InboundMessage,
    ) -> None:
        await self._send_direct(
            business,
            message.from_,
            "Seus dados de conversa e agendamentos foram excluídos. "
            "Se precisar de algo, é só chamar novamente.",
        )
        result = await delete_customer_data(
            session,
            business,
            self._calendar,
            message.from_,
            exclude_job_id=job.id,
        )
        await mark_done(session, job)
        logger.info(
            "worker_lgpd_delete",
            job_id=job.id,
            business_slug=business.slug,
            messages=result["messages"],
            appointments=result["appointments"],
            events=result["events"],
            jobs=result["jobs"],
        )

    async def _lgpd_export(
        self,
        session: AsyncSession,
        business: BusinessConfig,
        job: Job,
        message: InboundMessage,
    ) -> None:
        data = await export_customer_data(
            session,
            business_slug=business.slug,
            wa_id=message.from_,
        )
        payload = json.dumps(data, ensure_ascii=False, indent=2)
        if len(payload) > 3500:
            payload = payload[:3500] + "\n...[exportação truncada]"
        await self._send_direct(business, message.from_, payload)
        await mark_done(session, job)
        logger.info(
            "worker_lgpd_export",
            job_id=job.id,
            business_slug=business.slug,
            messages=len(data["messages"]),
            appointments=len(data["appointments"]),
        )

    async def _send_direct(
        self,
        business: BusinessConfig,
        wa_id: str,
        body: str,
    ) -> None:
        token = self._token_for(business)
        if token is None:
            logger.error("worker_missing_access_token_direct", business_slug=business.slug)
            return
        payload = build_graph_payload(
            OutboundJobPayload(wa_id=wa_id, message=TextOutbound(body=body[:4096]))
        )
        try:
            await self._sender.send(
                phone_number_id=business.phone_number_id,
                access_token=token,
                payload=payload,
            )
        except Exception:
            logger.exception("worker_direct_send_failed", business_slug=business.slug)

    def _retry_delay(self, job: Job) -> timedelta:
        exponent = max(job.attempts - 1, 0)
        seconds = min(self._settings.worker_backoff_seconds * (2**exponent), 3600.0)
        return timedelta(seconds=seconds)


def _message_text(message: InboundMessage) -> str | None:
    if message.type == "text" and message.text is not None:
        body = message.text.body.strip()
        return body or None
    return None


async def main() -> None:
    load_dotenv()
    settings = get_settings()
    configure_logging(level=settings.log_level, json_logs=settings.log_json)

    sender = WhatsAppClient(
        base_url=settings.whatsapp_graph_base_url,
        api_version=settings.whatsapp_api_version,
        timeout_seconds=settings.whatsapp_timeout_seconds,
    )
    llm = build_llm(settings)
    calendar = build_google_calendar(settings)
    worker = Worker(
        settings=settings,
        registry=BusinessRegistry(settings.business_config_dir),
        session_factory=get_sessionmaker(settings),
        sender=sender,
        llm=llm,
        calendar=calendar,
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
        if llm is not None:
            await llm.close()
        if calendar is not None:
            await calendar.close()
        await dispose_engines()
        logger.info("worker_stopped")


if __name__ == "__main__":
    asyncio.run(main())
