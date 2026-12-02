from __future__ import annotations

import itertools
import re
from datetime import time
from enum import StrEnum
from pathlib import Path
from typing import Any, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

SLUG_PATTERN = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
PHONE_NUMBER_ID_PATTERN = re.compile(r"^[0-9]{5,30}$")
WA_ID_PATTERN = re.compile(r"^[1-9][0-9]{7,14}$")
CURRENCY_PATTERN = re.compile(r"^[A-Z]{3}$")
ENV_NAME_PATTERN = re.compile(r"^[A-Z][A-Z0-9_]{2,80}$")


class BusinessConfigError(ValueError):
    """Raised when a business configuration cannot be loaded or validated."""


class Weekday(StrEnum):
    monday = "monday"
    tuesday = "tuesday"
    wednesday = "wednesday"
    thursday = "thursday"
    friday = "friday"
    saturday = "saturday"
    sunday = "sunday"


class TimeRange(BaseModel):
    model_config = ConfigDict(extra="forbid")

    open: time
    close: time

    @model_validator(mode="after")
    def close_must_be_after_open(self) -> TimeRange:
        if self.close <= self.open:
            raise ValueError("close must be after open")
        return self


def _validate_hours(hours: dict[Weekday, list[TimeRange]]) -> dict[Weekday, list[TimeRange]]:
    for day, ranges in hours.items():
        ordered = sorted(ranges, key=lambda item: item.open)
        for previous, current in itertools.pairwise(ordered):
            if current.open < previous.close:
                raise ValueError(f"overlapping intervals on {day.value}")
    return hours


class Professional(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    name: str = Field(min_length=1, max_length=100)
    working_hours: dict[Weekday, list[TimeRange]] | None = None

    @field_validator("id")
    @classmethod
    def validate_id(cls, value: str) -> str:
        if not SLUG_PATTERN.fullmatch(value):
            raise ValueError("must use lowercase letters, numbers and hyphens")
        return value

    @field_validator("working_hours")
    @classmethod
    def validate_working_hours(
        cls, value: dict[Weekday, list[TimeRange]] | None
    ) -> dict[Weekday, list[TimeRange]] | None:
        if value is None:
            return None
        return _validate_hours(value)


class Service(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    name: str = Field(min_length=1, max_length=100)
    duration_minutes: int = Field(ge=5, le=480)
    price_cents: int = Field(ge=0)
    professional_ids: list[str] = Field(min_length=1)
    description: str | None = Field(default=None, max_length=500)

    @field_validator("id")
    @classmethod
    def validate_id(cls, value: str) -> str:
        if not SLUG_PATTERN.fullmatch(value):
            raise ValueError("must use lowercase letters, numbers and hyphens")
        return value

    @field_validator("professional_ids")
    @classmethod
    def validate_professional_ids(cls, value: list[str]) -> list[str]:
        if len(value) != len(set(value)):
            raise ValueError("professional_ids must not contain duplicates")
        for professional_id in value:
            if not SLUG_PATTERN.fullmatch(professional_id):
                raise ValueError(f"invalid professional id: {professional_id}")
        return value


class BusinessConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: int = Field(default=1, ge=1, le=1)
    slug: str
    display_name: str = Field(min_length=1, max_length=120)
    timezone: str = "America/Sao_Paulo"
    currency: str = "BRL"
    address: str = Field(min_length=1, max_length=300)
    phone_number_id: str
    whatsapp_token_env: str = "WHATSAPP_ACCESS_TOKEN"
    owner_wa_id: str
    google_calendar_id: str | None = None
    assistant_name: str = Field(min_length=1, max_length=120)
    welcome_message: str = Field(min_length=1, max_length=1000)
    handoff_message: str = Field(min_length=1, max_length=1000)
    owner_alert_template: str | None = Field(default=None, max_length=120)
    reminder_day_before_template: str | None = Field(default=None, max_length=120)
    reminder_30m_template: str | None = Field(default=None, max_length=120)
    payment_mode: Literal["none", "optional", "required"] = "none"
    pay_now_discount_percent: int = Field(default=0, ge=0, le=50)
    pix_key: str | None = Field(default=None, max_length=200)
    payment_link: str | None = Field(default=None, max_length=500)
    business_hours: dict[Weekday, list[TimeRange]] = Field(default_factory=dict)
    slot_interval_minutes: int = Field(default=15, ge=5, le=60)
    buffer_minutes: int = Field(default=0, ge=0, le=60)
    min_notice_minutes: int = Field(default=120, ge=0)
    max_advance_days: int = Field(default=60, ge=1, le=365)
    professionals: list[Professional] = Field(min_length=1)
    services: list[Service] = Field(min_length=1)

    @field_validator("slug")
    @classmethod
    def validate_slug(cls, value: str) -> str:
        if not SLUG_PATTERN.fullmatch(value):
            raise ValueError("must use lowercase letters, numbers and hyphens")
        return value

    @field_validator("timezone")
    @classmethod
    def validate_timezone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError("unknown IANA timezone") from exc
        return value

    @field_validator("currency")
    @classmethod
    def validate_currency(cls, value: str) -> str:
        value = value.upper()
        if not CURRENCY_PATTERN.fullmatch(value):
            raise ValueError("must be a three-letter ISO 4217 code")
        return value

    @field_validator("phone_number_id")
    @classmethod
    def validate_phone_number_id(cls, value: str) -> str:
        if not PHONE_NUMBER_ID_PATTERN.fullmatch(value):
            raise ValueError("must contain only digits")
        return value

    @field_validator("whatsapp_token_env")
    @classmethod
    def validate_whatsapp_token_env(cls, value: str) -> str:
        if not ENV_NAME_PATTERN.fullmatch(value):
            raise ValueError("must be an uppercase environment variable name")
        return value

    @field_validator("owner_wa_id")
    @classmethod
    def validate_owner_wa_id(cls, value: str) -> str:
        if not WA_ID_PATTERN.fullmatch(value):
            raise ValueError("must be an international WhatsApp number with only digits")
        return value

    @field_validator(
        "google_calendar_id",
        "owner_alert_template",
        "reminder_day_before_template",
        "reminder_30m_template",
        "pix_key",
        "payment_link",
    )
    @classmethod
    def empty_string_to_none(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        return value or None

    @field_validator("business_hours")
    @classmethod
    def validate_business_hours(
        cls, value: dict[Weekday, list[TimeRange]]
    ) -> dict[Weekday, list[TimeRange]]:
        return _validate_hours(value)

    @model_validator(mode="after")
    def validate_references(self) -> BusinessConfig:
        professional_ids = [professional.id for professional in self.professionals]
        if len(professional_ids) != len(set(professional_ids)):
            raise ValueError("duplicate professional id")

        service_ids = [service.id for service in self.services]
        if len(service_ids) != len(set(service_ids)):
            raise ValueError("duplicate service id")

        known_professionals = set(professional_ids)
        for service in self.services:
            missing = set(service.professional_ids) - known_professionals
            if missing:
                raise ValueError(
                    f"service {service.id} references unknown professionals: {sorted(missing)}"
                )

        if not any(intervals for intervals in self.business_hours.values()):
            raise ValueError("business_hours must contain at least one open interval")

        return self

    def public_summary(self) -> dict[str, Any]:
        return {
            "slug": self.slug,
            "display_name": self.display_name,
            "timezone": self.timezone,
            "services": len(self.services),
            "professionals": len(self.professionals),
            "calendar_configured": self.google_calendar_id is not None,
        }


def _format_validation_error(path: Path, error: ValidationError) -> BusinessConfigError:
    details = "; ".join(
        f"{'.'.join(str(part) for part in item['loc'])}: {item['msg']}" for item in error.errors()
    )
    return BusinessConfigError(f"{path}: {details}")


def load_business_config(path: Path) -> BusinessConfig:
    if not path.is_file():
        raise BusinessConfigError(f"configuration file not found: {path}")

    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise BusinessConfigError(f"{path}: invalid YAML: {exc}") from exc

    if not isinstance(raw, dict):
        raise BusinessConfigError(f"{path}: top-level YAML value must be a mapping")

    try:
        return BusinessConfig.model_validate(raw)
    except ValidationError as exc:
        raise _format_validation_error(path, exc) from exc
