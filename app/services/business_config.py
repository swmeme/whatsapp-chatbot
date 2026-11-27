from __future__ import annotations

import os
import tempfile
from pathlib import Path

import yaml

from app.domain.business import BusinessConfig, BusinessConfigError, load_business_config


class BusinessRegistry:
    """Loads and indexes the tenant configurations stored on disk."""

    def __init__(self, config_dir: Path) -> None:
        self.config_dir = config_dir

    def _paths(self) -> list[Path]:
        if not self.config_dir.exists():
            return []
        paths = {*self.config_dir.glob("*.yaml"), *self.config_dir.glob("*.yml")}
        return sorted(path for path in paths if not path.name.startswith("."))

    def load_all(self) -> dict[str, BusinessConfig]:
        businesses: dict[str, BusinessConfig] = {}
        phone_number_ids: dict[str, Path] = {}
        calendar_ids: dict[str, Path] = {}

        for path in self._paths():
            config = load_business_config(path)

            if config.slug in businesses:
                raise BusinessConfigError(f"duplicate business slug: {config.slug}")

            if config.phone_number_id in phone_number_ids:
                raise BusinessConfigError(
                    f"phone_number_id {config.phone_number_id} is duplicated in {path}"
                )
            phone_number_ids[config.phone_number_id] = path

            if config.google_calendar_id is not None:
                if config.google_calendar_id in calendar_ids:
                    raise BusinessConfigError(
                        f"google_calendar_id {config.google_calendar_id} is duplicated in {path}"
                    )
                calendar_ids[config.google_calendar_id] = path

            businesses[config.slug] = config

        return businesses

    def get(self, slug: str) -> BusinessConfig:
        businesses = self.load_all()
        try:
            return businesses[slug]
        except KeyError as exc:
            raise BusinessConfigError(f"business not found: {slug}") from exc


def _assert_unique_against_existing(
    config: BusinessConfig,
    existing: dict[str, BusinessConfig],
) -> None:
    for other in existing.values():
        if other.slug == config.slug:
            continue
        if other.phone_number_id == config.phone_number_id:
            raise BusinessConfigError(f"phone_number_id already used by business {other.slug}")
        if (
            config.google_calendar_id is not None
            and other.google_calendar_id == config.google_calendar_id
        ):
            raise BusinessConfigError(f"google_calendar_id already used by business {other.slug}")


def _write_atomic(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        dir=path.parent,
        prefix=f".{path.stem}.",
        suffix=".tmp",
    )
    temporary_path = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temporary_path, 0o600)
        os.replace(temporary_path, path)
    except Exception:
        temporary_path.unlink(missing_ok=True)
        raise


def import_business_config(
    source: Path,
    config_dir: Path,
    *,
    replace: bool = False,
) -> tuple[BusinessConfig, Path]:
    config = load_business_config(source)
    existing = BusinessRegistry(config_dir).load_all()
    _assert_unique_against_existing(config, existing)

    destination = config_dir / f"{config.slug}.yaml"
    if destination.exists() and not replace:
        raise BusinessConfigError(
            f"business {config.slug} already exists; use --replace to update it"
        )

    payload = config.model_dump(mode="json", exclude_none=True)
    content = yaml.safe_dump(
        payload,
        allow_unicode=True,
        sort_keys=False,
        default_flow_style=False,
    )
    _write_atomic(destination, content)
    return config, destination
