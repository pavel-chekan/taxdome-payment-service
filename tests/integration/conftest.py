from __future__ import annotations

import asyncio
import os
import subprocess
import sys
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID, uuid4

import asyncpg
import httpx
import pytest
from asyncpg.exceptions import (
    DuplicateDatabaseError,
    InsufficientPrivilegeError,
    InvalidCatalogNameError,
)
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import NullPool

from app.api.dependencies import get_session
from app.config import get_settings
from app.db.session import (
    create_engine,
    create_session_factory,
    validate_database_url,
)
from app.main import create_app
from app.models.firm import Firm

PROJECT_ROOT = Path(__file__).resolve().parents[2]
INTEGRATION_ROOT = Path(__file__).resolve().parent
TEST_DATABASE_NAME = "firm_payments_test"
DEFAULT_BASE_DATABASE_URL = "postgresql+asyncpg://postgres:postgres@localhost:5432/firm_payments"

_CREATEDB_GUIDANCE = (
    "Cannot create the test database because the PostgreSQL role lacks CREATEDB; "
    'grant it with "ALTER ROLE <role> CREATEDB" or create the database with "createdb".'
)


def _build_test_database_url(base_url: str) -> str:
    raw = base_url.strip() or DEFAULT_BASE_DATABASE_URL
    validated = validate_database_url(raw)
    return (
        make_url(validated).set(database=TEST_DATABASE_NAME).render_as_string(hide_password=False)
    )


def _asyncpg_dsn(url: str, *, database: str | None = None) -> str:
    parsed = make_url(url)
    if database is not None:
        parsed = parsed.set(database=database)

    query = dict(parsed.query)
    ssl_value = query.pop("ssl", None)
    if ssl_value is not None:
        query.setdefault("sslmode", ssl_value)

    return parsed.set(drivername="postgresql", query=query).render_as_string(hide_password=False)


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    for item in items:
        if Path(str(item.path)).is_relative_to(INTEGRATION_ROOT):
            item.add_marker(pytest.mark.integration)


@pytest.fixture(scope="session")
def test_database_url() -> str:
    try:
        return _build_test_database_url(get_settings().database_url)
    except (ValueError, ArgumentError) as exc:
        pytest.fail(str(exc), pytrace=False)


@pytest.fixture(scope="session")
def migrated_test_database_url(test_database_url: str) -> str:
    asyncio.run(_ensure_test_database_exists(test_database_url))

    result = subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=PROJECT_ROOT,
        env={**os.environ, "DATABASE_URL": test_database_url},
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    if result.returncode != 0:
        pytest.fail(
            f"alembic upgrade head failed for test database {TEST_DATABASE_NAME!r}:\n"
            f"STDOUT:\n{result.stdout}\nSTDERR:\n{result.stderr}",
            pytrace=False,
        )

    return test_database_url


async def _ensure_test_database_exists(url: str) -> None:
    dsn = _asyncpg_dsn(url)
    try:
        connection = await asyncpg.connect(dsn=dsn)
    except InvalidCatalogNameError:
        await _create_test_database(url)
        return
    except InsufficientPrivilegeError as exc:
        raise RuntimeError(_CREATEDB_GUIDANCE) from exc

    await connection.close()


async def _create_test_database(url: str) -> None:
    parsed = make_url(url)
    database = parsed.database
    if database is None:
        raise RuntimeError("Test database URL must include a database name")

    maintenance_dsn = _asyncpg_dsn(url, database="postgres")
    try:
        connection = await asyncpg.connect(dsn=maintenance_dsn)
    except InsufficientPrivilegeError as exc:
        raise RuntimeError(_CREATEDB_GUIDANCE) from exc

    try:
        try:
            await connection.execute(f'CREATE DATABASE "{database}"')
        except DuplicateDatabaseError:
            pass
        except InsufficientPrivilegeError as exc:
            raise RuntimeError(_CREATEDB_GUIDANCE) from exc
    finally:
        await connection.close()


async def _truncate_tables(engine: AsyncEngine) -> None:
    async with engine.begin() as connection:
        await connection.execute(text("SET LOCAL lock_timeout = '5s'"))
        await connection.execute(text("TRUNCATE TABLE payments, firms RESTART IDENTITY"))


@pytest.fixture
async def db_engine(migrated_test_database_url: str) -> AsyncIterator[AsyncEngine]:
    engine = create_engine(migrated_test_database_url)
    await _truncate_tables(engine)

    try:
        yield engine
    finally:
        await engine.dispose()

        cleanup_engine = create_async_engine(
            migrated_test_database_url,
            poolclass=NullPool,
        )
        try:
            await _truncate_tables(cleanup_engine)
        finally:
            await cleanup_engine.dispose()


@pytest.fixture
def session_factory(
    db_engine: AsyncEngine,
) -> async_sessionmaker[AsyncSession]:
    return create_session_factory(db_engine)


@pytest.fixture
async def db_session(
    session_factory: async_sessionmaker[AsyncSession],
) -> AsyncIterator[AsyncSession]:
    async with session_factory() as session:
        yield session


@pytest.fixture
def make_firm(
    session_factory: async_sessionmaker[AsyncSession],
) -> Callable[..., Awaitable[Firm]]:
    async def _make_firm(
        *,
        name: str = "Test Firm",
        balance_cents: int = 100_000,
        firm_uuid: UUID | None = None,
    ) -> Firm:
        firm = Firm(
            name=name,
            balance_cents=balance_cents,
            uuid=firm_uuid or uuid4(),
        )
        async with session_factory() as session, session.begin():
            session.add(firm)
            await session.flush()

        return firm

    return _make_firm


@dataclass(frozen=True, slots=True)
class ChallengeFirms:
    pinecrest: Firm
    lopez: Firm
    nair: Firm


@pytest.fixture
async def challenge_firms(
    make_firm: Callable[..., Awaitable[Firm]],
) -> ChallengeFirms:
    pinecrest = await make_firm(
        name="Pinecrest CPA Group",
        balance_cents=5_000_000,
        firm_uuid=UUID("3f1c9a2e-7b4d-4c1e-9a55-2d8e6f0b7c41"),
    )
    lopez = await make_firm(
        name="Lopez Bookkeeping",
        balance_cents=50_000,
        firm_uuid=UUID("8b2e4c71-0d3a-4f6e-b1c9-5a7d2e9f4c10"),
    )
    nair = await make_firm(
        name="Nair Tax Services",
        balance_cents=200_000,
        firm_uuid=UUID("e5f18b3c-2a9d-4c07-8e6b-1d4a7f9c3b25"),
    )

    return ChallengeFirms(pinecrest=pinecrest, lopez=lopez, nair=nair)


@pytest.fixture
def api_app(session_factory) -> Iterator[FastAPI]:
    application = create_app()
    sessions: list[AsyncSession] = []

    async def override_get_session() -> AsyncIterator[AsyncSession]:
        async with session_factory() as session:
            sessions.append(session)
            yield session

    application.dependency_overrides[get_session] = override_get_session
    application.state.test_sessions = sessions

    try:
        yield application
    finally:
        application.dependency_overrides.clear()


@pytest.fixture
def make_api_client(api_app: FastAPI) -> Callable[..., httpx.AsyncClient]:
    def _make(*, raise_app_exceptions: bool = True) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            transport=httpx.ASGITransport(
                app=api_app,
                raise_app_exceptions=raise_app_exceptions,
            ),
            base_url="http://test",
        )

    return _make


@pytest.fixture
async def api_client(
    make_api_client: Callable[..., httpx.AsyncClient],
) -> AsyncIterator[httpx.AsyncClient]:
    async with make_api_client() as client:
        yield client
