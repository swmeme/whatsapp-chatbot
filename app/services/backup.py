"""SQLite backup helper."""

from __future__ import annotations

import sqlite3
from pathlib import Path


class BackupError(Exception):
    pass


def sqlite_path_from_url(database_url: str) -> Path:
    if not database_url.startswith("sqlite"):
        raise BackupError("backup is implemented only for SQLite")
    if "://" not in database_url:
        raise BackupError("invalid SQLite URL")
    raw = database_url.split("://", 1)[1]
    if raw.startswith("//") or raw.startswith("/"):
        raw = raw[1:]
    return Path(raw)


def backup_sqlite_database(database_url: str, destination: Path) -> Path:
    source = sqlite_path_from_url(database_url)
    if not source.is_file():
        raise BackupError(f"database file not found: {source}")

    destination.parent.mkdir(parents=True, exist_ok=True)
    with (
        sqlite3.connect(source) as source_connection,
        sqlite3.connect(destination) as destination_connection,
    ):
        source_connection.backup(destination_connection)
    return destination
