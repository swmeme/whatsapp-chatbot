"""Tool schemas and execution for the receptionist agent."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.formatting import format_price
from app.db.models import Appointment, Conversation, LlmUsage
from app.domain.business import BusinessConfig
from app.domain.calendar import CalendarError, CalendarGateway
from app.services.appointments import (
    AppointmentError,
    AppointmentNotFound,
    ProfessionalNotAvailable,
    ServiceNotFound,
    SlotUnavailable,
    book_appointment,
    cancel_appointment,
    get_appointment,
    get_service,
    list_availability,
    list_customer_appointments,
    reschedule_appointment,
)
from app.services.availability import AvailabilityError
from app.services.conversations import as_utc
from app.services.owner_alerts import (
    EVENT_TYPES,
    notify_owner,
    preference_enabled,
    set_preference,
)

TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "list_services",
            "description": "Lista os serviços, preços, duração e profissionais habilitados.",
            "parameters": {
                "type": "object",
                "properties": {},
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_availability",
            "description": (
                "Consulta horários livres para um serviço em um dia. "
                "A data deve estar no formato YYYY-MM-DD, no fuso do negócio."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "service_id": {"type": "string", "description": "id do serviço"},
                    "date": {"type": "string", "description": "data YYYY-MM-DD"},
                    "professional_id": {
                        "type": "string",
                        "description": "opcional; id do profissional preferido",
                    },
                },
                "required": ["service_id", "date"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_my_appointments",
            "description": "Lista os agendamentos confirmados futuros deste cliente.",
            "parameters": {
                "type": "object",
                "properties": {},
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "book_appointment",
            "description": (
                "Cria um agendamento. Só use um horário retornado por list_availability. "
                "O start deve ser ISO 8601 no fuso do negócio."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "service_id": {"type": "string"},
                    "professional_id": {"type": "string"},
                    "start": {
                        "type": "string",
                        "description": "início ISO 8601, ex. 2026-12-01T14:30:00-03:00",
                    },
                    "customer_name": {"type": "string"},
                    "payment_choice": {
                        "type": "string",
                        "enum": ["now", "local"],
                        "description": "now = pagar agora; local = pagar no local",
                    },
                },
                "required": ["service_id", "professional_id", "start", "customer_name"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "reschedule_appointment",
            "description": (
                "Remarca um agendamento existente para um novo horário livre. "
                "Use list_my_appointments antes para obter o appointment_id."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "appointment_id": {"type": "string"},
                    "new_start": {"type": "string", "description": "novo início ISO 8601"},
                },
                "required": ["appointment_id", "new_start"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "cancel_appointment",
            "description": "Cancela um agendamento confirmado deste cliente.",
            "parameters": {
                "type": "object",
                "properties": {
                    "appointment_id": {"type": "string"},
                },
                "required": ["appointment_id"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "confirm_appointment",
            "description": (
                "Confirma a presença do cliente no próximo agendamento confirmado dele. "
                "Use quando o cliente responder CONFIRMO ou disser que vai comparecer."
            ),
            "parameters": {
                "type": "object",
                "properties": {},
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "notify_late",
            "description": (
                "Registra que o cliente vai se atrasar e avisa o dono. "
                "Use quando o cliente disser que está atrasado ou vai chegar mais tarde."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "minutes": {
                        "type": "integer",
                        "description": "minutos de atraso estimados",
                        "minimum": 1,
                        "maximum": 240,
                    },
                    "reason": {
                        "type": "string",
                        "description": "motivo curto, se o cliente informou",
                    },
                },
                "required": ["minutes"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "transfer_to_human",
            "description": (
                "Transfere a conversa para uma pessoa. Use em reclamação, desconto, "
                "dúvida de saúde/pele, pedido explícito, opt-out ou assunto fora do escopo."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "reason": {"type": "string", "description": "motivo curto da transferência"},
                },
                "required": ["reason"],
                "additionalProperties": False,
            },
        },
    },
]


OWNER_TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "list_today_appointments",
            "description": "Lista os agendamentos confirmados de hoje do negócio.",
            "parameters": {
                "type": "object",
                "properties": {},
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_appointments",
            "description": "Lista agendamentos confirmados em um período de até 31 dias.",
            "parameters": {
                "type": "object",
                "properties": {
                    "from_date": {"type": "string", "description": "data inicial YYYY-MM-DD"},
                    "to_date": {"type": "string", "description": "data final YYYY-MM-DD"},
                },
                "required": ["from_date", "to_date"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_daily_summary",
            "description": "Resumo operacional de hoje: agendamentos, atrasos e pagamentos.",
            "parameters": {
                "type": "object",
                "properties": {},
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "confirm_payment",
            "description": "Confirma que o pagamento de um agendamento foi recebido.",
            "parameters": {
                "type": "object",
                "properties": {
                    "appointment_id": {"type": "string"},
                },
                "required": ["appointment_id"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "set_alert_preference",
            "description": "Liga ou desliga um tipo de alerta operacional do dono.",
            "parameters": {
                "type": "object",
                "properties": {
                    "event_type": {"type": "string", "enum": list(EVENT_TYPES)},
                    "enabled": {"type": "boolean"},
                },
                "required": ["event_type", "enabled"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_alert_preferences",
            "description": "Mostra quais alertas operacionais estão ligados.",
            "parameters": {
                "type": "object",
                "properties": {},
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_usage",
            "description": "Mostra o consumo de tokens e custo estimado de LLM hoje.",
            "parameters": {
                "type": "object",
                "properties": {},
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "reschedule_appointment",
            "description": "Remarca qualquer agendamento do negócio.",
            "parameters": {
                "type": "object",
                "properties": {
                    "appointment_id": {"type": "string"},
                    "new_start": {"type": "string", "description": "novo início ISO 8601"},
                },
                "required": ["appointment_id", "new_start"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "cancel_appointment",
            "description": "Cancela qualquer agendamento do negócio.",
            "parameters": {
                "type": "object",
                "properties": {
                    "appointment_id": {"type": "string"},
                },
                "required": ["appointment_id"],
                "additionalProperties": False,
            },
        },
    },
]

OWNER_ONLY_TOOLS = {
    "list_today_appointments",
    "list_appointments",
    "get_daily_summary",
    "confirm_payment",
    "set_alert_preference",
    "list_alert_preferences",
    "get_usage",
}


@dataclass
class ToolContext:
    session: AsyncSession
    calendar: CalendarGateway | None
    business: BusinessConfig
    conversation: Conversation
    wa_id: str
    now: datetime
    role: str = "customer"


class ListAvailabilityArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    service_id: str = Field(min_length=1)
    date: str = Field(min_length=10, max_length=10)
    professional_id: str | None = None


class BookArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    service_id: str = Field(min_length=1)
    professional_id: str = Field(min_length=1)
    start: str = Field(min_length=10)
    customer_name: str = Field(min_length=1, max_length=200)
    payment_choice: str | None = None


class RescheduleArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    appointment_id: str = Field(min_length=1)
    new_start: str = Field(min_length=10)


class CancelArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    appointment_id: str = Field(min_length=1)


class TransferArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: str = Field(min_length=1, max_length=500)


class NotifyLateArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    minutes: int = Field(ge=1, le=240)
    reason: str | None = Field(default=None, max_length=300)


class OwnerDateRangeArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    from_date: str = Field(min_length=10, max_length=10)
    to_date: str = Field(min_length=10, max_length=10)


class ConfirmPaymentArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    appointment_id: str = Field(min_length=1)


class AlertPreferenceArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    event_type: str
    enabled: bool


async def execute_tool(
    name: str,
    arguments: dict[str, Any],
    context: ToolContext,
) -> dict[str, Any]:
    if name in OWNER_ONLY_TOOLS and context.role != "owner":
        return {
            "error": "forbidden",
            "message": "ferramenta disponível apenas para o dono",
        }
    try:
        if name == "list_services":
            return _list_services(context)
        if name == "list_today_appointments":
            return await _list_today(context)
        if name == "list_appointments":
            return await _list_appointments(OwnerDateRangeArgs.model_validate(arguments), context)
        if name == "get_daily_summary":
            return await _daily_summary(context)
        if name == "confirm_payment":
            return await _confirm_payment(ConfirmPaymentArgs.model_validate(arguments), context)
        if name == "set_alert_preference":
            return await _set_alert_preference(
                AlertPreferenceArgs.model_validate(arguments), context
            )
        if name == "list_alert_preferences":
            return await _list_alert_preferences(context)
        if name == "get_usage":
            return await _get_usage(context)
        if name == "list_availability":
            return await _list_availability(ListAvailabilityArgs.model_validate(arguments), context)
        if name == "list_my_appointments":
            return await _list_my_appointments(context)
        if name == "book_appointment":
            return await _book(BookArgs.model_validate(arguments), context)
        if name == "reschedule_appointment":
            return await _reschedule(RescheduleArgs.model_validate(arguments), context)
        if name == "cancel_appointment":
            return await _cancel(CancelArgs.model_validate(arguments), context)
        if name == "confirm_appointment":
            return await _confirm(context)
        if name == "notify_late":
            return await _notify_late(NotifyLateArgs.model_validate(arguments), context)
        if name == "transfer_to_human":
            args = TransferArgs.model_validate(arguments)
            return {"status": "handoff_requested", "reason": args.reason}
        return {"error": "unknown_tool", "message": f"ferramenta desconhecida: {name}"}
    except ValidationError:
        return {"error": "invalid_arguments", "message": "argumentos inválidos"}
    except SlotUnavailable:
        return {
            "error": "slot_unavailable",
            "message": "esse horário não está mais disponível; consulte outra opção",
        }
    except AppointmentNotFound:
        return {"error": "appointment_not_found", "message": "agendamento não encontrado"}
    except ProfessionalNotAvailable:
        return {
            "error": "professional_not_available",
            "message": "esse profissional não atende o serviço escolhido",
        }
    except ServiceNotFound:
        return {"error": "service_not_found", "message": "serviço não encontrado"}
    except AvailabilityError as exc:
        return {"error": "invalid_request", "message": str(exc)}
    except CalendarError:
        return {
            "error": "calendar_unavailable",
            "message": "a agenda está indisponível no momento; transfira para humano",
        }
    except AppointmentError as exc:
        return {"error": "appointment_error", "message": str(exc)}
    except ValueError:
        return {"error": "invalid_date", "message": "data ou horário inválido"}


def _list_services(context: ToolContext) -> dict[str, Any]:
    business = context.business
    return {
        "services": [
            {
                "id": service.id,
                "name": service.name,
                "duration_minutes": service.duration_minutes,
                "price": format_price(service.price_cents, business.currency),
                "professional_ids": service.professional_ids,
            }
            for service in business.services
        ]
    }


async def _list_availability(
    args: ListAvailabilityArgs,
    context: ToolContext,
) -> dict[str, Any]:
    day = date.fromisoformat(args.date)
    slots = await list_availability(
        context.session,
        context.calendar,
        context.business,
        service_id=args.service_id,
        start_date=day,
        end_date=day,
        now=context.now,
        professional_ids=[args.professional_id] if args.professional_id else None,
    )
    names = {professional.id: professional.name for professional in context.business.professionals}
    return {
        "date": day.isoformat(),
        "timezone": context.business.timezone,
        "slots": [
            {
                "start": slot.start.isoformat(),
                "end": slot.end.isoformat(),
                "professionals": [
                    {"id": professional_id, "name": names.get(professional_id, professional_id)}
                    for professional_id in slot.professional_ids
                ],
            }
            for slot in slots[:24]
        ],
    }


async def _list_my_appointments(context: ToolContext) -> dict[str, Any]:
    rows = await list_customer_appointments(
        context.session,
        business_slug=context.business.slug,
        customer_wa_id=context.wa_id,
    )
    now = context.now.astimezone(UTC)
    future = [
        appointment
        for appointment in rows
        if as_utc(appointment.starts_at) >= now - timedelta(hours=1)
    ]
    return {
        "appointments": [
            _appointment_summary(context.business, appointment) for appointment in future
        ]
    }


async def _book(args: BookArgs, context: ToolContext) -> dict[str, Any]:
    service = get_service(context.business, args.service_id)
    try:
        payment_status, payment_amount, payment_method = _payment_terms(
            context.business,
            service.price_cents,
            args.payment_choice,
        )
    except ValueError as exc:
        if str(exc) == "payment_choice_required":
            return {
                "error": "payment_choice_required",
                "message": "pergunte se o cliente quer pagar agora ou no local",
            }
        return {
            "error": "payment_method_not_configured",
            "message": "o negócio não configurou Pix ou link para pagamento agora",
        }

    start = datetime.fromisoformat(args.start)
    appointment = await book_appointment(
        context.session,
        context.calendar,
        context.business,
        service_id=args.service_id,
        professional_id=args.professional_id,
        start=start,
        customer_wa_id=context.wa_id,
        customer_name=args.customer_name,
        now=context.now,
        payment_status=payment_status,
        payment_amount_cents=payment_amount,
        payment_method=payment_method,
    )
    summary = _appointment_summary(context.business, appointment)
    payment = _payment_instructions(
        context.business,
        payment_status,
        payment_amount,
        payment_method,
    )
    await notify_owner(
        context.session,
        context.business,
        context.conversation,
        event_type="new_booking",
        dedupe_key=f"booking:{appointment.id}",
        text=(
            f"Novo agendamento: {appointment.customer_name}, {summary['service_name']}, "
            f"{summary['start']}. Pagamento: {payment_status}."
        ),
        appointment_id=appointment.id,
    )
    return {
        "status": "booked",
        "appointment": summary,
        "payment": payment,
    }


def _payment_terms(
    business: BusinessConfig,
    service_price_cents: int,
    choice: str | None,
) -> tuple[str, int | None, str | None]:
    if business.payment_mode == "none":
        return "not_required", None, None

    if choice not in {"now", "local"}:
        if business.payment_mode == "required":
            raise ValueError("payment_choice_required")
        choice = "local"

    if choice == "now":
        if not business.pix_key and not business.payment_link:
            raise ValueError("payment_method_not_configured")
        discount = business.pay_now_discount_percent
        amount = service_price_cents * (100 - discount) // 100
        method = "link" if business.payment_link else "pix"
        return "pending", amount, method

    return "pending", service_price_cents, "local"


def _payment_instructions(
    business: BusinessConfig,
    status: str,
    amount_cents: int | None,
    method: str | None,
) -> dict[str, Any] | None:
    if status == "not_required" or amount_cents is None:
        return None

    amount = format_price(amount_cents, business.currency)
    if method == "local":
        return {
            "status": status,
            "amount_cents": amount_cents,
            "amount": amount,
            "method": "local",
            "instructions": f"Pagamento no local: {amount}.",
        }
    if method == "link":
        return {
            "status": status,
            "amount_cents": amount_cents,
            "amount": amount,
            "method": "link",
            "payment_link": business.payment_link,
            "instructions": f"Pagamento agora: {amount} pelo link {business.payment_link}.",
        }
    return {
        "status": status,
        "amount_cents": amount_cents,
        "amount": amount,
        "method": "pix",
        "pix_key": business.pix_key,
        "instructions": (
            f"Pagamento agora: {amount} via Pix. Chave: {business.pix_key}. Envie o comprovante."
        ),
    }


async def _reschedule(args: RescheduleArgs, context: ToolContext) -> dict[str, Any]:
    existing = await get_appointment(
        context.session,
        business_slug=context.business.slug,
        appointment_id=args.appointment_id,
    )
    if context.role != "owner" and existing.customer_wa_id != context.wa_id:
        return {"error": "appointment_not_found", "message": "agendamento não encontrado"}

    appointment = await reschedule_appointment(
        context.session,
        context.calendar,
        context.business,
        appointment_id=args.appointment_id,
        new_start=datetime.fromisoformat(args.new_start),
        now=context.now,
    )
    summary = _appointment_summary(context.business, appointment)
    await notify_owner(
        context.session,
        context.business,
        context.conversation,
        event_type="reschedule",
        dedupe_key=f"reschedule:{appointment.id}:{appointment.starts_at.isoformat()}",
        text=(
            f"Agendamento remarcado: {appointment.customer_name}, "
            f"{summary['service_name']}, novo horário {summary['start']}."
        ),
        appointment_id=appointment.id,
    )
    return {
        "status": "rescheduled",
        "appointment": summary,
    }


async def _cancel(args: CancelArgs, context: ToolContext) -> dict[str, Any]:
    existing = await get_appointment(
        context.session,
        business_slug=context.business.slug,
        appointment_id=args.appointment_id,
    )
    if context.role != "owner" and existing.customer_wa_id != context.wa_id:
        return {"error": "appointment_not_found", "message": "agendamento não encontrado"}

    appointment = await cancel_appointment(
        context.session,
        context.calendar,
        context.business,
        appointment_id=args.appointment_id,
    )
    summary = _appointment_summary(context.business, appointment)
    await notify_owner(
        context.session,
        context.business,
        context.conversation,
        event_type="cancellation",
        dedupe_key=f"cancellation:{appointment.id}",
        text=(
            f"Agendamento cancelado: {appointment.customer_name}, "
            f"{summary['service_name']}, {summary['start']}."
        ),
        appointment_id=appointment.id,
    )
    return {
        "status": "cancelled",
        "appointment": summary,
    }


async def _confirm(context: ToolContext) -> dict[str, Any]:
    appointment = await _next_appointment(context)
    if appointment is None:
        return {
            "error": "appointment_not_found",
            "message": "não encontrei um agendamento futuro para confirmar",
        }
    appointment.attendance_confirmed_at = context.now
    await context.session.flush()
    return {
        "status": "confirmed",
        "appointment": _appointment_summary(context.business, appointment),
    }


async def _notify_late(args: NotifyLateArgs, context: ToolContext) -> dict[str, Any]:
    appointment = await _next_appointment(context)
    if appointment is None:
        return {
            "error": "appointment_not_found",
            "message": "não encontrei um agendamento futuro para registrar o atraso",
        }

    appointment.late_notified_at = context.now
    appointment.late_minutes = args.minutes
    await context.session.flush()
    summary = _appointment_summary(context.business, appointment)
    reason = f" Motivo: {args.reason}." if args.reason else ""
    await notify_owner(
        context.session,
        context.business,
        context.conversation,
        event_type="late",
        dedupe_key=f"late:{appointment.id}:{context.now.date().isoformat()}",
        text=(
            f"Atenção: {appointment.customer_name} avisou que vai atrasar "
            f"{args.minutes} min. Horário: {summary['start']}.{reason}"
        ),
        appointment_id=appointment.id,
    )
    return {
        "status": "late_notified",
        "minutes": args.minutes,
        "appointment": summary,
    }


async def _next_appointment(context: ToolContext) -> Appointment | None:
    now = context.now.astimezone(UTC)
    return await context.session.scalar(
        select(Appointment)
        .where(
            Appointment.business_slug == context.business.slug,
            Appointment.customer_wa_id == context.wa_id,
            Appointment.status == "confirmed",
            Appointment.starts_at >= now - timedelta(hours=1),
        )
        .order_by(Appointment.starts_at)
        .limit(1)
    )


async def _list_today(context: ToolContext) -> dict[str, Any]:
    timezone = ZoneInfo(context.business.timezone)
    today = context.now.astimezone(timezone).date()
    return await _list_between(context, today, today)


async def _list_appointments(
    args: OwnerDateRangeArgs,
    context: ToolContext,
) -> dict[str, Any]:
    try:
        from_date = date.fromisoformat(args.from_date)
        to_date = date.fromisoformat(args.to_date)
    except ValueError:
        return {"error": "invalid_date", "message": "use datas YYYY-MM-DD"}
    return await _list_between(context, from_date, to_date)


async def _list_between(
    context: ToolContext,
    from_date: date,
    to_date: date,
) -> dict[str, Any]:
    if from_date > to_date:
        return {"error": "invalid_date", "message": "data inicial maior que a final"}
    if (to_date - from_date).days > 31:
        return {"error": "invalid_date", "message": "período máximo de 31 dias"}

    timezone = ZoneInfo(context.business.timezone)
    start = datetime.combine(from_date, time.min, tzinfo=timezone).astimezone(UTC)
    end = datetime.combine(to_date + timedelta(days=1), time.min, tzinfo=timezone).astimezone(UTC)
    rows = await context.session.scalars(
        select(Appointment)
        .where(
            Appointment.business_slug == context.business.slug,
            Appointment.status == "confirmed",
            Appointment.starts_at >= start,
            Appointment.starts_at < end,
        )
        .order_by(Appointment.starts_at)
    )
    return {
        "from_date": from_date.isoformat(),
        "to_date": to_date.isoformat(),
        "appointments": [
            _appointment_summary(context.business, appointment) for appointment in rows
        ],
    }


async def _daily_summary(context: ToolContext) -> dict[str, Any]:
    timezone = ZoneInfo(context.business.timezone)
    today = context.now.astimezone(timezone).date()
    data = await _list_between(context, today, today)
    if "error" in data:
        return data
    appointments = data["appointments"]
    revenue_cents = sum(item["payment_amount_cents"] or 0 for item in appointments)
    late = sum(1 for item in appointments if item["late_minutes"])
    pending = sum(1 for item in appointments if item["payment_status"] == "pending")
    return {
        "date": today.isoformat(),
        "appointments": len(appointments),
        "late": late,
        "pending_payments": pending,
        "revenue_cents": revenue_cents,
        "revenue": format_price(revenue_cents, context.business.currency),
    }


async def _confirm_payment(
    args: ConfirmPaymentArgs,
    context: ToolContext,
) -> dict[str, Any]:
    appointment = await get_appointment(
        context.session,
        business_slug=context.business.slug,
        appointment_id=args.appointment_id,
    )
    appointment.payment_status = "paid"
    appointment.payment_confirmed_at = context.now
    if appointment.payment_amount_cents is None:
        service = next(
            (item for item in context.business.services if item.id == appointment.service_id),
            None,
        )
        if service is not None:
            appointment.payment_amount_cents = service.price_cents
    await context.session.flush()
    return {
        "status": "payment_confirmed",
        "appointment": _appointment_summary(context.business, appointment),
    }


async def _set_alert_preference(
    args: AlertPreferenceArgs,
    context: ToolContext,
) -> dict[str, Any]:
    if args.event_type not in EVENT_TYPES:
        return {
            "error": "unknown_event",
            "message": f"eventos válidos: {', '.join(EVENT_TYPES)}",
        }
    await set_preference(
        context.session,
        business_slug=context.business.slug,
        event_type=args.event_type,
        enabled=args.enabled,
    )
    return {"event_type": args.event_type, "enabled": args.enabled}


async def _list_alert_preferences(context: ToolContext) -> dict[str, Any]:
    preferences = {}
    for event_type in EVENT_TYPES:
        preferences[event_type] = await preference_enabled(
            context.session,
            business_slug=context.business.slug,
            event_type=event_type,
        )
    return {"preferences": preferences}


async def _get_usage(context: ToolContext) -> dict[str, Any]:
    timezone = ZoneInfo(context.business.timezone)
    today = context.now.astimezone(timezone).date()
    start = datetime.combine(today, time.min, tzinfo=timezone).astimezone(UTC)
    end = start + timedelta(days=1)
    row = await context.session.execute(
        select(
            func.coalesce(func.sum(LlmUsage.total_tokens), 0),
            func.coalesce(func.sum(LlmUsage.cost_usd), 0.0),
        ).where(
            LlmUsage.business_slug == context.business.slug,
            LlmUsage.created_at >= start,
            LlmUsage.created_at < end,
        )
    )
    tokens, cost = row.one()
    return {
        "tokens": int(tokens or 0),
        "cost_usd": round(float(cost or 0.0), 4),
    }


def _appointment_summary(business: BusinessConfig, appointment: Appointment) -> dict[str, Any]:
    timezone = ZoneInfo(business.timezone)
    start = as_utc(appointment.starts_at).astimezone(timezone)
    end = as_utc(appointment.ends_at).astimezone(timezone)
    service = next(
        (item for item in business.services if item.id == appointment.service_id),
        None,
    )
    professional = next(
        (item for item in business.professionals if item.id == appointment.professional_id),
        None,
    )
    return {
        "appointment_id": appointment.id,
        "service_id": appointment.service_id,
        "service_name": service.name if service else appointment.service_id,
        "professional_id": appointment.professional_id,
        "professional_name": professional.name if professional else appointment.professional_id,
        "customer_name": appointment.customer_name,
        "customer_wa_id": appointment.customer_wa_id,
        "start": start.isoformat(),
        "end": end.isoformat(),
        "status": appointment.status,
        "attendance_confirmed": appointment.attendance_confirmed_at is not None,
        "late_minutes": appointment.late_minutes,
        "payment_status": appointment.payment_status,
        "payment_amount_cents": appointment.payment_amount_cents,
        "payment_amount": (
            format_price(appointment.payment_amount_cents, business.currency)
            if appointment.payment_amount_cents is not None
            else None
        ),
        "payment_method": appointment.payment_method,
    }
