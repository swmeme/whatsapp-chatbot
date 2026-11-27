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
