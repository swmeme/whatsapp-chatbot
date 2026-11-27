from functools import lru_cache
from pathlib import Path

from pydantic import Field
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


@lru_cache
def get_settings() -> Settings:
    return Settings()
