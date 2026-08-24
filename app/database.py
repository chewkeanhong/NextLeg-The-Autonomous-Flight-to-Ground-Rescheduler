"""Async SQLAlchemy database engine and session factory for NextLeg.

Uses aiosqlite as the async driver. The database file is stored alongside the
project root (``nextleg.db``) for simplicity in hackathon environments.

Usage in FastAPI endpoints::

    from app.database import get_session
    from sqlalchemy.ext.asyncio import AsyncSession

    @router.get("/users")
    async def list_users(session: AsyncSession = Depends(get_session)):
        ...
"""

from __future__ import annotations

import os
from datetime import datetime, timezone
from typing import Any, AsyncGenerator

from sqlalchemy import DateTime, TypeDecorator
from sqlalchemy.engine import Dialect
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase

# Resolve the database path relative to the project root.
_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_DB_PATH = os.path.join(_PROJECT_ROOT, "nextleg.db")

DATABASE_URL = os.getenv(
    "NEXTLEG_DATABASE_URL",
    f"sqlite+aiosqlite:///{_DB_PATH}",
)

engine = create_async_engine(
    DATABASE_URL,
    echo=False,
    future=True,
)

async_session_factory = async_sessionmaker(
    engine,
    class_=AsyncSession,
    expire_on_commit=False,
)


class Base(DeclarativeBase):
    """Declarative base for all NextLeg ORM models."""

    pass


class TZDateTime(TypeDecorator[datetime]):
    """Timezone-preserving DateTime for backends that discard tzinfo.

    SQLite has no native timezone-aware datetime type: values written with an
    offset come back naive, which breaks arithmetic against aware datetimes
    (``TypeError: can't subtract offset-naive and offset-aware datetimes``).

    This decorator normalizes every value to UTC on write and re-attaches
    ``timezone.utc`` on read, so the ORM always hands back aware datetimes.
    """

    impl = DateTime
    cache_ok = True

    def process_bind_param(
        self, value: datetime | None, dialect: Dialect
    ) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None:
            # Treat naive input as already-UTC rather than guessing a locale.
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)

    def process_result_value(
        self, value: Any, dialect: Dialect
    ) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)


async def init_db() -> None:
    """Create all tables if they do not already exist.

    Call once during application startup (e.g. in a FastAPI lifespan handler).
    """
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)


async def get_session() -> AsyncGenerator[AsyncSession, None]:
    """FastAPI dependency that yields a scoped async session."""
    async with async_session_factory() as session:
        yield session
