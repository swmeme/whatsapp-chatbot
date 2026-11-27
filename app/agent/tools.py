"""Tool schemas and execution for the receptionist agent."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.formatting import format_price
from app.db.models import Appointment, Conversation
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
    list_availability,
    list_customer_appointments,
    reschedule_appointment,
)
from app.services.availability import AvailabilityError
from app.services.conversations import as_utc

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


@dataclass
class ToolContext:
    session: AsyncSession
    calendar: CalendarGateway | None
    business: BusinessConfig
    conversation: Conversation
    wa_id: str
    now: datetime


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


async def execute_tool(
    name: str,
    arguments: dict[str, Any],
    context: ToolContext,
) -> dict[str, Any]:
    try:
        if name == "list_services":
            return _list_services(context)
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
    )
    return {
        "status": "booked",
        "appointment": _appointment_summary(context.business, appointment),
    }


async def _reschedule(args: RescheduleArgs, context: ToolContext) -> dict[str, Any]:
    existing = await get_appointment(
        context.session,
        business_slug=context.business.slug,
        appointment_id=args.appointment_id,
    )
    if existing.customer_wa_id != context.wa_id:
        return {"error": "appointment_not_found", "message": "agendamento não encontrado"}

    appointment = await reschedule_appointment(
        context.session,
        context.calendar,
        context.business,
        appointment_id=args.appointment_id,
        new_start=datetime.fromisoformat(args.new_start),
        now=context.now,
    )
    return {
        "status": "rescheduled",
        "appointment": _appointment_summary(context.business, appointment),
    }


async def _cancel(args: CancelArgs, context: ToolContext) -> dict[str, Any]:
    existing = await get_appointment(
        context.session,
        business_slug=context.business.slug,
        appointment_id=args.appointment_id,
    )
    if existing.customer_wa_id != context.wa_id:
        return {"error": "appointment_not_found", "message": "agendamento não encontrado"}

    appointment = await cancel_appointment(
        context.session,
        context.calendar,
        context.business,
        appointment_id=args.appointment_id,
    )
    return {
        "status": "cancelled",
        "appointment": _appointment_summary(context.business, appointment),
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
        "start": start.isoformat(),
        "end": end.isoformat(),
        "status": appointment.status,
    }
