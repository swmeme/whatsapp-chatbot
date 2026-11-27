from collections.abc import Iterator
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from app.cli import app
from app.core.config import get_settings
from app.domain.business import load_business_config

EXAMPLE_PATH = Path(__file__).parents[1] / "examples" / "barbearia.yaml"
runner = CliRunner()


@pytest.fixture(autouse=True)
def _clear_settings_cache() -> Iterator[None]:
    yield
    get_settings.cache_clear()


def _set_config_dir(monkeypatch: pytest.MonkeyPatch, path: Path) -> None:
    monkeypatch.setenv("BUSINESS_CONFIG_DIR", str(path))
    get_settings.cache_clear()


def test_import_and_list(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _set_config_dir(monkeypatch, tmp_path)

    result = runner.invoke(app, ["business", "import", str(EXAMPLE_PATH)])

    assert result.exit_code == 0, result.output
    installed = tmp_path / "barbearia-do-joao.yaml"
    assert installed.exists()
    assert load_business_config(installed).slug == "barbearia-do-joao"

    listing = runner.invoke(app, ["business", "list"])
    assert listing.exit_code == 0
    assert "barbearia-do-joao" in listing.output
    assert "Barbearia do João" in listing.output


def test_import_requires_replace(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _set_config_dir(monkeypatch, tmp_path)

    first = runner.invoke(app, ["business", "import", str(EXAMPLE_PATH)])
    assert first.exit_code == 0, first.output

    second = runner.invoke(app, ["business", "import", str(EXAMPLE_PATH)])
    assert second.exit_code == 1
    assert "already exists" in second.output

    replaced = runner.invoke(
        app,
        ["business", "import", str(EXAMPLE_PATH), "--replace"],
    )
    assert replaced.exit_code == 0, replaced.output


def test_validate_invalid_file(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    invalid = tmp_path / "invalido.yaml"
    invalid.write_text(yaml.safe_dump({"slug": "x"}), encoding="utf-8")

    result = runner.invoke(app, ["business", "validate", str(invalid)])

    assert result.exit_code == 1
    assert "Configuração inválida" in result.output
