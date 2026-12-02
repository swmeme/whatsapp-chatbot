from functools import lru_cache
from pathlib import Path

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app import __version__


class Settings(BaseSettings):
    """Runtime configuration loaded from environment variables."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    app_name: str = "WhatsApp Receptionist"
    app_env: str = "development"
    app_version: str = __version__
    log_level: str = "INFO"
    log_json: bool = False
    domain: str = "localhost"
    database_url: str = "sqlite+aiosqlite:///./data/app.db"
    business_config_dir: Path = Field(default=Path("./config/businesses"))

    whatsapp_app_secret: SecretStr | None = None
    whatsapp_verify_token: SecretStr | None = None
    whatsapp_access_token: SecretStr | None = None
    whatsapp_api_version: str = "v23.0"
    whatsapp_graph_base_url: str = "https://graph.facebook.com"
    max_webhook_body_bytes: int = Field(default=1_000_000, ge=1024, le=10_000_000)

    worker_poll_interval_seconds: float = Field(default=1.0, gt=0, le=60)
    worker_lock_timeout_seconds: int = Field(default=300, ge=30, le=3600)
    worker_max_attempts: int = Field(default=5, ge=1, le=20)
    worker_backoff_seconds: float = Field(default=30.0, gt=0, le=3600)
    conversation_window_hours: int = Field(default=24, ge=1, le=72)
    whatsapp_timeout_seconds: float = Field(default=15.0, gt=0, le=60)

    google_service_account_json: SecretStr | None = None
    google_service_account_file: Path | None = None
    google_calendar_timeout_seconds: float = Field(default=15.0, gt=0, le=60)

    llm_api_key: SecretStr | None = None
    llm_base_url: str = "https://api.openai.com/v1"
    llm_model: str = "gpt-4.1-mini"
    llm_temperature: float = Field(default=0.2, ge=0, le=2)
    llm_max_tokens: int = Field(default=600, ge=64, le=4096)
    llm_timeout_seconds: float = Field(default=30.0, gt=0, le=120)
    llm_max_tool_rounds: int = Field(default=4, ge=1, le=10)
    llm_history_messages: int = Field(default=20, ge=2, le=100)

    summary_min_messages: int = Field(default=40, ge=0, le=200)
    summary_window_messages: int = Field(default=40, ge=2, le=200)

    llm_daily_token_limit: int = Field(default=200_000, ge=1_000, le=100_000_000)
    llm_daily_cost_limit_usd: float | None = Field(default=None, gt=0)
    llm_input_cost_per_1m_usd: float = Field(default=0.0, ge=0)
    llm_output_cost_per_1m_usd: float = Field(default=0.0, ge=0)
    budget_alert_template: str | None = None

    antispam_max_messages_per_minute: int = Field(default=10, ge=1, le=100)
    antispam_window_seconds: int = Field(default=60, ge=10, le=600)
    data_retention_days: int = Field(default=365, ge=1, le=3650)
    retention_interval_hours: int = Field(default=24, ge=1, le=168)
    reminder_poll_interval_seconds: int = Field(default=60, ge=10, le=600)

    @field_validator(
        "whatsapp_app_secret",
        "whatsapp_verify_token",
        "whatsapp_access_token",
        "google_service_account_json",
        "llm_api_key",
        mode="before",
    )
    @classmethod
    def blank_secret_is_none(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value


@lru_cache
def get_settings() -> Settings:
    return Settings()
