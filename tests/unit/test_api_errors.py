from __future__ import annotations

from uuid import uuid4

import httpx
import pytest

from app.api.dependencies import get_session
from app.api.errors import (
    CODE_INSUFFICIENT_FUNDS,
    CODE_PAYEE_NOT_FOUND,
    CODE_PAYER_NOT_FOUND,
    MESSAGE_INSUFFICIENT_FUNDS,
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
    mapped = map_domain_error(
        InsufficientFundsError(
            payer_firm_uuid=uuid4(),
            required_cents=150_075,
            available_cents=100_000,
        )
    )

    assert mapped == (
        422,
        build_error_body(
            code=CODE_INSUFFICIENT_FUNDS,
            message=MESSAGE_INSUFFICIENT_FUNDS,
            required_cents=150_075,
            available_cents=100_000,
        ),
    )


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
    assert response.json() == build_internal_error_body()
    for forbidden in ("secret-unknown-domain", "DomainError", "Traceback"):
        assert forbidden not in response.text
