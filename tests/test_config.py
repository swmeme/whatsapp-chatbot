from pathlib import Path

import pytest

from app.core.config import Settings


def test_settings_read_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("LOG_JSON", "true")
    monkeypatch.setenv("DATABASE_URL", "sqlite+aiosqlite:////data/app.db")
    monkeypatch.setenv("BUSINESS_CONFIG_DIR", "/data/businesses")

    settings = Settings(_env_file=None)

    assert settings.app_env == "production"
    assert settings.log_json is True
    assert settings.database_url == "sqlite+aiosqlite:////data/app.db"
    assert settings.business_config_dir == Path("/data/businesses")


def test_blank_secrets_become_none(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("WHATSAPP_APP_SECRET", "")
    monkeypatch.setenv("WHATSAPP_VERIFY_TOKEN", "   ")
    monkeypatch.setenv("WHATSAPP_ACCESS_TOKEN", "")
    monkeypatch.setenv("LLM_API_KEY", "")
    monkeypatch.setenv("GOOGLE_SERVICE_ACCOUNT_JSON", "")

    settings = Settings(_env_file=None)

    assert settings.whatsapp_app_secret is None
    assert settings.whatsapp_verify_token is None
    assert settings.whatsapp_access_token is None
    assert settings.llm_api_key is None
    assert settings.google_service_account_json is None
