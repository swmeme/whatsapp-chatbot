"""Database engine, session factory and FastAPI dependency."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Annotated, Any

from fastapi import Depends
from sqlalchemy import event
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.core.config import Settings, get_settings

_ENGINES: dict[str, AsyncEngine] = {}
_SESSIONMAKERS: dict[str, async_sessionmaker[AsyncSession]] = {}


def _sqlite_pragmas(dbapi_connection: Any, _connection_record: Any) -> None:
    cursor = dbapi_connection.cursor()
    try:
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.execute("PRAGMA busy_timeout=5000")
    finally:
        cursor.close()


def build_engine(database_url: str) -> AsyncEngine:
    engine = create_async_engine(
        database_url,
        pool_pre_ping=True,
        future=True,
    )
    if database_url.startswith("sqlite"):
        event.listen(engine.sync_engine, "connect", _sqlite_pragmas)
    return engine


def _engine_for(database_url: str) -> AsyncEngine:
    engine = _ENGINES.get(database_url)
    if engine is None:
        engine = build_engine(database_url)
        _ENGINES[database_url] = engine
    return engine


def _sessionmaker_for(database_url: str) -> async_sessionmaker[AsyncSession]:
    factory = _SESSIONMAKERS.get(database_url)
    if factory is None:
        factory = async_sessionmaker(
            bind=_engine_for(database_url),
            expire_on_commit=False,
            autoflush=False,
        )
        _SESSIONMAKERS[database_url] = factory
    return factory


async def dispose_engines() -> None:
    """Dispose cached engines, e.g. on application shutdown or between tests."""
    for engine in list(_ENGINES.values()):
        await engine.dispose()
    _ENGINES.clear()
    _SESSIONMAKERS.clear()


def get_sessionmaker(settings: Settings) -> async_sessionmaker[AsyncSession]:
    return _sessionmaker_for(settings.database_url)


async def get_session(
    settings: Annotated[Settings, Depends(get_settings)],
) -> AsyncIterator[AsyncSession]:
    async with _sessionmaker_for(settings.database_url)() as session:
        yield session
