from __future__ import annotations

import hashlib
import hmac
import json
import shutil
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api.webhook import get_registry
from app.core.config import Settings, get_settings
from app.db.base import Base
from app.db.session import build_engine, get_session
from app.domain.business import BusinessConfig, load_business_config
from app.main import app
from app.services.business_config import BusinessRegistry

EXAMPLE_PATH = Path(__file__).parents[1] / "examples" / "barbearia.yaml"
APP_SECRET = "test-app-secret"
VERIFY_TOKEN = "test-verify-token"


@pytest.fixture
async def session_factory(tmp_path: Path) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = build_engine(f"sqlite+aiosqlite:///{tmp_path / 'test.db'}")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(bind=engine, expire_on_commit=False, autoflush=False)
    yield factory
    await engine.dispose()


@pytest.fixture
def business() -> BusinessConfig:
    return load_business_config(EXAMPLE_PATH)


@pytest.fixture
async def api(
    tmp_path: Path,
    session_factory: async_sessionmaker[AsyncSession],
) -> AsyncIterator[AsyncClient]:
    config_dir = tmp_path / "businesses"
    config_dir.mkdir()
    shutil.copy(EXAMPLE_PATH, config_dir / "barbearia.yaml")

    settings = Settings(
        _env_file=None,
        app_env="test",
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'test.db'}",
        business_config_dir=config_dir,
        whatsapp_app_secret=APP_SECRET,
        whatsapp_verify_token=VERIFY_TOKEN,
        antispam_max_messages_per_minute=2,
    )

    async def override_session() -> AsyncIterator[AsyncSession]:
        async with session_factory() as session:
            yield session

    app.dependency_overrides[get_session] = override_session
    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[get_registry] = lambda: BusinessRegistry(config_dir)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        yield client

    app.dependency_overrides.clear()


@pytest.fixture
def sign() -> Callable[[bytes], str]:
    def _sign(body: bytes) -> str:
        digest = hmac.new(APP_SECRET.encode(), body, hashlib.sha256).hexdigest()
        return f"sha256={digest}"

    return _sign


def make_payload(
    *,
    message_id: str = "wamid.1",
    phone_number_id: str = "123456789012345",
    wa_id: str = "5511999999999",
) -> dict[str, Any]:
    return {
        "object": "whatsapp_business_account",
        "entry": [
            {
                "id": "waba-id",
                "changes": [
                    {
                        "field": "messages",
                        "value": {
                            "messaging_product": "whatsapp",
                            "metadata": {
                                "display_phone_number": "15550000000",
                                "phone_number_id": phone_number_id,
                            },
                            "contacts": [{"profile": {"name": "Ana"}, "wa_id": wa_id}],
                            "messages": [
                                {
                                    "from": wa_id,
                                    "id": message_id,
                                    "timestamp": "1700000000",
                                    "type": "text",
                                    "text": {"body": "Olá"},
                                }
                            ],
                        },
                    }
                ],
            }
        ],
    }


def make_status_payload(
    *,
    message_id: str = "wamid.1",
    phone_number_id: str = "123456789012345",
) -> dict[str, Any]:
    return {
        "object": "whatsapp_business_account",
        "entry": [
            {
                "id": "waba-id",
                "changes": [
                    {
                        "field": "messages",
                        "value": {
                            "messaging_product": "whatsapp",
                            "metadata": {
                                "display_phone_number": "15550000000",
                                "phone_number_id": phone_number_id,
                            },
                            "statuses": [
                                {
                                    "id": message_id,
                                    "status": "delivered",
                                    "timestamp": "1700000001",
                                    "recipient_id": "5511999999999",
                                }
                            ],
                        },
                    }
                ],
            }
        ],
    }


async def post_json(
    client: AsyncClient,
    payload: dict[str, Any],
    sign: Callable[[bytes], str],
) -> Any:
    body = json.dumps(payload).encode()
    return await client.post(
        "/webhooks/whatsapp",
        content=body,
        headers={
            "content-type": "application/json",
            "x-hub-signature-256": sign(body),
        },
    )
