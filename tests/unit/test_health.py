from __future__ import annotations

import asyncio

import httpx
import pytest

from app.config import get_settings
from app.main import app, create_app


async def test_health_returns_ok() -> None:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_settings_reads_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("LOG_LEVEL", "DEBUG")
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://user:pass@localhost:5432/db")

    settings = get_settings()

    assert settings.app_env == "test"
    assert settings.log_level == "DEBUG"
    assert settings.database_url == "postgresql+asyncpg://user:pass@localhost:5432/db"


def test_settings_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("APP_NAME", "APP_ENV", "LOG_LEVEL", "DATABASE_URL"):
        monkeypatch.delenv(name, raising=False)

    settings = get_settings()

    assert settings.app_name == "firm-payments"
    assert settings.app_env == "development"
    assert settings.log_level == "INFO"
    assert settings.database_url == ""


async def test_lifespan_creates_disposes_and_clears_state(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(
        "DATABASE_URL",
        "postgresql+asyncpg://postgres:postgres@localhost:1/firm_payments",
    )
    disposed: list[bool] = []

    class FakeEngine:
        async def dispose(self) -> None:
            disposed.append(True)

    fake_engine = FakeEngine()
    monkeypatch.setattr("app.main.create_engine", lambda url: fake_engine)

    application = create_app()
    async with application.router.lifespan_context(application):
        assert application.state.db_engine is fake_engine
        assert application.state.session_factory is not None

    assert disposed == [True]
    assert application.state.db_engine is None
    assert application.state.session_factory is None


def test_lifespan_fails_fast_without_database_url(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DATABASE_URL", raising=False)
    application = create_app()

    async def enter_lifespan() -> None:
        async with application.router.lifespan_context(application):
            pass

    with pytest.raises(ValueError, match="DATABASE_URL"):
        asyncio.run(enter_lifespan())
