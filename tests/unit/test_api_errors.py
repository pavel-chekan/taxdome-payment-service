from __future__ import annotations

import asyncio
import os
import subprocess
import sys
from pathlib import Path
from uuid import uuid4

import httpx
import pytest

from app.api.dependencies import get_session
from app.api.errors import (
    CODE_INSUFFICIENT_FUNDS,
    CODE_INTERNAL_ERROR,
    CODE_PAYEE_NOT_FOUND,
    CODE_PAYER_NOT_FOUND,
    MESSAGE_INSUFFICIENT_FUNDS,
    MESSAGE_INTERNAL_ERROR,
    MESSAGE_PAYEE_NOT_FOUND,
    MESSAGE_PAYER_NOT_FOUND,
    build_error_body,
    build_internal_error_body,
    format_validation_errors,
    map_domain_error,
)
from app.exceptions import (
    DomainError,
    InsufficientFundsError,
    PayeeNotFoundError,
    PayerNotFoundError,
)
from app.main import create_app
from app.services.bulk_payment import BulkPaymentService

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def test_format_validation_errors_sanitizes_and_preserves_literals() -> None:
    errors = [
        {
            "type": "value_error",
            "loc": ("body", "payments", 0, "amount"),
            "msg": "Value error, Amount $100 is invalid",
            "input": "$100",
            "ctx": {"error": ValueError("secret context")},
            "url": "https://errors.pydantic.dev/example",
            "doc_url": "https://docs.example",
            "extra": "drop me",
        }
    ]

    formatted = format_validation_errors(errors)

    assert formatted == [
        {
            "loc": ["body", "payments", 0, "amount"],
            "msg": "Amount $100 is invalid",
            "type": "value_error",
        }
    ]


def test_format_validation_errors_handles_json_invalid_and_root_loc() -> None:
    errors = [
        {
            "type": "json_invalid",
            "loc": ("body", 10),
            "msg": "JSON decode error",
            "input": {},
            "ctx": {"error": "bad json"},
        },
        {"type": "missing", "loc": (), "msg": "Field required"},
        {"loc": ("body", "payments")},
    ]

    formatted = format_validation_errors(errors)

    assert formatted == [
        {"loc": ["body", 10], "msg": "JSON decode error", "type": "json_invalid"},
        {"loc": [], "msg": "Field required", "type": "missing"},
        {"loc": ["body", "payments"], "msg": "Invalid value", "type": "value_error"},
    ]


def test_map_payer_not_found() -> None:
    payer_firm_uuid = uuid4()

    mapped = map_domain_error(PayerNotFoundError(payer_firm_uuid))

    assert mapped == (
        404,
        build_error_body(
            code=CODE_PAYER_NOT_FOUND,
            message=MESSAGE_PAYER_NOT_FOUND,
            payer_firm_uuid=str(payer_firm_uuid),
        ),
    )


def test_map_payee_not_found_preserves_order() -> None:
    first = uuid4()
    second = uuid4()

    mapped = map_domain_error(PayeeNotFoundError((first, second, first)))

    assert mapped == (
        422,
        build_error_body(
            code=CODE_PAYEE_NOT_FOUND,
            message=MESSAGE_PAYEE_NOT_FOUND,
            missing_payee_uuids=[str(first), str(second), str(first)],
        ),
    )


def test_map_insufficient_funds_exact_body() -> None:
    payer_firm_uuid = uuid4()

    mapped = map_domain_error(
        InsufficientFundsError(
            payer_firm_uuid=payer_firm_uuid,
            required_cents=150_075,
            available_cents=100_000,
        )
    )

    assert mapped == (
        422,
        {
            "detail": {
                "code": "insufficient_funds",
                "message": "Insufficient balance",
                "required_cents": 150_075,
                "available_cents": 100_000,
            }
        },
    )
    assert mapped[1]["detail"]["code"] == CODE_INSUFFICIENT_FUNDS
    assert mapped[1]["detail"]["message"] == MESSAGE_INSUFFICIENT_FUNDS


def test_map_unknown_domain_error_returns_none() -> None:
    class UnknownDomainError(DomainError):
        pass

    assert map_domain_error(UnknownDomainError("boom")) is None


async def test_unknown_domain_error_becomes_constant_internal_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class UnknownDomainError(DomainError):
        pass

    application = create_app()

    async def override_get_session():
        yield object()

    async def explode(self, request) -> None:
        raise UnknownDomainError("secret-unknown-domain")

    monkeypatch.setattr(BulkPaymentService, "execute", explode)
    application.dependency_overrides[get_session] = override_get_session
    try:
        transport = httpx.ASGITransport(app=application, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.post(
                "/v1/firm-payments",
                json={
                    "payer_firm_uuid": str(uuid4()),
                    "payments": [{"amount": "1.00", "payee_firm_uuid": str(uuid4())}],
                },
            )
    finally:
        application.dependency_overrides.clear()

    assert response.status_code == 500
    assert response.json() == {
        "detail": {
            "code": "internal_error",
            "message": "Internal server error",
        }
    }
    for forbidden in ("secret-unknown-domain", "DomainError", "Traceback"):
        assert forbidden not in response.text


def test_internal_error_body_is_constant() -> None:
    assert build_internal_error_body() == {
        "detail": {
            "code": CODE_INTERNAL_ERROR,
            "message": MESSAGE_INTERNAL_ERROR,
        }
    }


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


def test_importing_app_main_without_database_url_is_side_effect_free() -> None:
    env = os.environ.copy()
    env.pop("DATABASE_URL", None)
    env["PYTHONPATH"] = str(PROJECT_ROOT)

    code = (
        "from app.main import app\n"
        "assert app.state.db_engine is None\n"
        "assert app.state.session_factory is None\n"
        "assert '/v1/firm-payments' in app.openapi()['paths']\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=PROJECT_ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout == ""


async def test_request_without_lifespan_returns_constant_internal_error() -> None:
    application = create_app()
    transport = httpx.ASGITransport(app=application, raise_app_exceptions=False)
    payload = {
        "payer_firm_uuid": str(uuid4()),
        "payments": [{"amount": "1.00", "payee_firm_uuid": str(uuid4())}],
    }

    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post("/v1/firm-payments", json=payload)

    assert response.status_code == 500
    assert response.json() == build_internal_error_body()
    assert "session factory" not in response.text.lower()


def test_openapi_documents_post_201_and_422() -> None:
    schema = create_app().openapi()
    operation = schema["paths"]["/v1/firm-payments"]["post"]

    assert "201" in operation["responses"]
    assert "422" in operation["responses"]
    created_schema = operation["responses"]["201"]["content"]["application/json"]["schema"]
    assert created_schema["$ref"].endswith("/BulkPaymentResponse")


async def test_default_http_exception_behavior_is_preserved() -> None:
    application = create_app()
    transport = httpx.ASGITransport(app=application)

    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        method_response = await client.get("/v1/firm-payments")
        missing_response = await client.post("/v1/does-not-exist", json={})

    assert method_response.status_code == 405
    assert "POST" in method_response.headers["allow"]
    assert missing_response.status_code == 404
