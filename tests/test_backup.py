from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from app.services.backup import BackupError, backup_sqlite_database, sqlite_path_from_url


def test_sqlite_path_from_url() -> None:
    assert sqlite_path_from_url("sqlite+aiosqlite:///./data/app.db") == Path("data/app.db")
    assert sqlite_path_from_url("sqlite+aiosqlite:////data/app.db") == Path("/data/app.db")


def test_backup_copies_database(tmp_path: Path) -> None:
    source = tmp_path / "app.db"
    with sqlite3.connect(source) as connection:
        connection.execute("CREATE TABLE items (id INTEGER PRIMARY KEY, name TEXT)")
        connection.execute("INSERT INTO items (name) VALUES ('teste')")

    destination = tmp_path / "backup.db"
    result = backup_sqlite_database(f"sqlite+aiosqlite:///{source}", destination)

    assert result == destination
    with sqlite3.connect(destination) as connection:
        row = connection.execute("SELECT name FROM items").fetchone()
    assert row == ("teste",)


def test_backup_rejects_non_sqlite() -> None:
    with pytest.raises(BackupError):
        sqlite_path_from_url("postgresql+asyncpg://localhost/app")
