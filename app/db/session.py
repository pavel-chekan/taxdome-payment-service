from __future__ import annotations

from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

ASYNC_POSTGRES_SCHEME = "postgresql+asyncpg://"


def validate_database_url(url: str) -> str:
    """Return a stripped database URL, rejecting empty or non-async URLs."""
    normalized = url.strip()
    if not normalized:
        raise ValueError("DATABASE_URL is not set")
    if not normalized.startswith(ASYNC_POSTGRES_SCHEME):
        raise ValueError(f"DATABASE_URL must start with {ASYNC_POSTGRES_SCHEME!r}")
    return normalized


def create_engine(url: str, *, echo: bool = False) -> AsyncEngine:
    return create_async_engine(
        validate_database_url(url),
        pool_pre_ping=True,
        echo=echo,
    )


def create_session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, expire_on_commit=False, autoflush=False)
