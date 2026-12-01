from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from app.domain.business import BusinessConfig, BusinessConfigError, load_business_config
from app.services.business_config import BusinessRegistry

EXAMPLE_PATH = Path(__file__).parents[1] / "examples" / "barbearia.yaml"


def _example_data() -> dict[str, object]:
    raw = yaml.safe_load(EXAMPLE_PATH.read_text(encoding="utf-8"))
    assert isinstance(raw, dict)
    return raw


def _write_yaml(path: Path, data: dict[str, object]) -> None:
    path.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")


def test_example_is_valid() -> None:
    config = load_business_config(EXAMPLE_PATH)

    assert config.slug == "barbearia-do-joao"
    assert config.timezone == "America/Sao_Paulo"
    assert len(config.services) == 4
    assert len(config.professionals) == 2
    assert config.public_summary()["calendar_configured"] is True


def test_duplicate_service_id_is_rejected() -> None:
    data = _example_data()
    services = data["services"]
    assert isinstance(services, list)
    services.append(services[0])

    with pytest.raises(ValidationError, match="duplicate service id"):
        BusinessConfig.model_validate(data)


def test_unknown_professional_is_rejected() -> None:
    data = _example_data()
    services = data["services"]
    assert isinstance(services, list)
    first = services[0]
    assert isinstance(first, dict)
    first["professional_ids"] = ["inexistente"]

    with pytest.raises(ValidationError, match="unknown professionals"):
        BusinessConfig.model_validate(data)


def test_overlapping_business_hours_are_rejected() -> None:
    data = _example_data()
    hours = data["business_hours"]
    assert isinstance(hours, dict)
    hours["monday"] = [
        {"open": "09:00", "close": "13:00"},
        {"open": "12:00", "close": "18:00"},
    ]

    with pytest.raises(ValidationError, match="overlapping intervals"):
        BusinessConfig.model_validate(data)


def test_invalid_timezone_is_rejected() -> None:
    data = _example_data()
    data["timezone"] = "Marte/Olympus"

    with pytest.raises(ValidationError, match="unknown IANA timezone"):
        BusinessConfig.model_validate(data)


def test_invalid_whatsapp_token_env_is_rejected() -> None:
    data = _example_data()
    data["whatsapp_token_env"] = "token minusculo"

    with pytest.raises(ValidationError, match="uppercase environment variable"):
        BusinessConfig.model_validate(data)


def test_registry_rejects_duplicate_phone_number_id(tmp_path: Path) -> None:
    first = _example_data()
    second = _example_data()
    second["slug"] = "outra-barbearia"
    second["google_calendar_id"] = None
    _write_yaml(tmp_path / "primeira.yaml", first)
    _write_yaml(tmp_path / "segunda.yaml", second)

    with pytest.raises(BusinessConfigError, match="phone_number_id"):
        BusinessRegistry(tmp_path).load_all()


def test_missing_file_is_reported(tmp_path: Path) -> None:
    with pytest.raises(BusinessConfigError, match="not found"):
        load_business_config(tmp_path / "nao-existe.yaml")
