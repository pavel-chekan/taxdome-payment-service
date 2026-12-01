from __future__ import annotations

import logging
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy import event, func, select
from sqlalchemy.orm import Session

from app.api.dependencies import get_session
from app.api.errors import build_internal_error_body
from app.main import create_app
from app.models.firm import Firm
from app.models.payment import Payment
from app.services.bulk_payment import BulkPaymentService

VALID_PAYER_UUID = "3f1c9a2e-7b4d-4c1e-9a55-2d8e6f0b7c41"
VALID_PAYEE_UUID = "8b2e4c71-0d3a-4f6e-b1c9-5a7d2e9f4c10"


def _base_payload() -> dict[str, object]:
    return {
        "payer_firm_uuid": VALID_PAYER_UUID,
        "payments": [
            {
                "amount": "1.00",
                "payee_firm_uuid": VALID_PAYEE_UUID,
            }
        ],
    }


def _payment(*, amount: object = "1.00", payee_uuid: object = VALID_PAYEE_UUID) -> dict:
    return {"amount": amount, "payee_firm_uuid": payee_uuid}


def _payload(payer_uuid: UUID, payments: list[dict]) -> dict[str, object]:
    return {
        "payer_firm_uuid": str(payer_uuid),
        "payments": payments,
    }


async def _balances(session_factory) -> dict[UUID, int]:
    async with session_factory() as session:
        firms = (await session.scalars(select(Firm))).all()

    return {firm.uuid: firm.balance_cents for firm in firms}


async def _payment_rows(session_factory) -> list[Payment]:
    async with session_factory() as session:
        return list((await session.scalars(select(Payment).order_by(Payment.id))).all())


@pytest.fixture
def api_app(session_factory):
    application = create_app()
    sessions = []

    async def override_get_session():
        async with session_factory() as session:
            sessions.append(session)
            yield session

    application.dependency_overrides[get_session] = override_get_session
    application.state.test_sessions = sessions

    yield application

    application.dependency_overrides.clear()


@pytest.fixture
async def api_client(api_app):
    transport = httpx.ASGITransport(app=api_app)

    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        yield client


async def test_canonical_sample_returns_201_and_persists(
    challenge_firms, api_client, session_factory
) -> None:
    pinecrest = challenge_firms.pinecrest
    lopez = challenge_firms.lopez
    nair = challenge_firms.nair
    payload = _payload(
        pinecrest.uuid,
        [
            {
                "amount": "1200.75",
                "payee_firm_uuid": str(lopez.uuid),
                "description": "Bookkeeping cleanup, 3 clients",
            },
            {
                "amount": "300",
                "payee_firm_uuid": str(nair.uuid),
                "description": "Referral fee, 2 clients",
            },
        ],
    )

    response = await api_client.post("/v1/firm-payments", json=payload)

    assert response.status_code == 201
    assert response.json() == {
        "status": "created",
        "total_amount_cents": 150_075,
        "payments_created": 2,
    }
    assert await _balances(session_factory) == {
        pinecrest.uuid: 4_849_925,
        lopez.uuid: 170_075,
        nair.uuid: 230_000,
    }

    rows = await _payment_rows(session_factory)
    assert [
        (row.payer_firm_id, row.payee_firm_id, row.amount_cents, row.description) for row in rows
    ] == [
        (pinecrest.id, lopez.id, 120_075, "Bookkeeping cleanup, 3 clients"),
        (pinecrest.id, nair.id, 30_000, "Referral fee, 2 clients"),
    ]


async def test_201_is_returned_only_after_commit(api_client, make_firm) -> None:
    payer = await make_firm(balance_cents=100_000)
    payee = await make_firm(balance_cents=0)
    payload = _payload(payer.uuid, [_payment(amount="10.00", payee_uuid=str(payee.uuid))])
    timeline: list[str] = []

    def record_after_commit(session) -> None:
        timeline.append("after_commit")

    event.listen(Session, "after_commit", record_after_commit)
    try:
        response = await api_client.post("/v1/firm-payments", json=payload)
        timeline.append("http_201")
    finally:
        event.remove(Session, "after_commit", record_after_commit)

    assert response.status_code == 201
    assert timeline == ["after_commit", "http_201"]


async def test_commit_failure_returns_constant_internal_error(
    api_app, make_firm, session_factory
) -> None:
    payer = await make_firm(balance_cents=100_000)
    payee = await make_firm(balance_cents=0)
    payload = _payload(payer.uuid, [_payment(amount="10.00", payee_uuid=str(payee.uuid))])

    def fail_before_commit(session) -> None:
        raise RuntimeError("simulated commit failure")

    event.listen(Session, "before_commit", fail_before_commit)
    try:
        transport = httpx.ASGITransport(app=api_app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.post("/v1/firm-payments", json=payload)
    finally:
        event.remove(Session, "before_commit", fail_before_commit)

    assert response.status_code == 500
    assert response.json() == build_internal_error_body()
    assert "simulated commit failure" not in response.text
    assert await _balances(session_factory) == {payer.uuid: 100_000, payee.uuid: 0}
    assert await _payment_rows(session_factory) == []


async def test_insufficient_funds_returns_exact_body(
    make_firm, api_client, session_factory
) -> None:
    payer = await make_firm(balance_cents=100_000)
    first_payee = await make_firm(balance_cents=0)
    second_payee = await make_firm(balance_cents=0)
    payload = _payload(
        payer.uuid,
        [
            _payment(amount="1200.75", payee_uuid=str(first_payee.uuid)),
            _payment(amount="300", payee_uuid=str(second_payee.uuid)),
        ],
    )

    response = await api_client.post("/v1/firm-payments", json=payload)

    assert response.status_code == 422
    assert response.json() == {
        "detail": {
            "code": "insufficient_funds",
            "message": "Insufficient balance",
            "required_cents": 150_075,
            "available_cents": 100_000,
        }
    }
    assert await _balances(session_factory) == {
        payer.uuid: 100_000,
        first_payee.uuid: 0,
        second_payee.uuid: 0,
    }
    assert await _payment_rows(session_factory) == []


async def test_unknown_payer_returns_404(make_firm, api_client, session_factory) -> None:
    payee = await make_firm(balance_cents=0)
    unknown_payer_uuid = uuid4()
    payload = _payload(
        unknown_payer_uuid,
        [_payment(amount="10.00", payee_uuid=str(payee.uuid))],
    )

    response = await api_client.post("/v1/firm-payments", json=payload)

    assert response.status_code == 404
    assert response.json() == {
        "detail": {
            "code": "payer_not_found",
            "message": "Payer firm not found",
            "payer_firm_uuid": str(unknown_payer_uuid),
        }
    }
    assert await _balances(session_factory) == {payee.uuid: 0}
    assert await _payment_rows(session_factory) == []


async def test_unknown_payees_are_deduplicated_and_ordered(
    make_firm, api_client, session_factory
) -> None:
    payer = await make_firm(balance_cents=100)
    known_payee = await make_firm(balance_cents=0)
    first_unknown = uuid4()
    second_unknown = uuid4()
    payload = _payload(
        payer.uuid,
        [
            _payment(amount="50.00", payee_uuid=str(known_payee.uuid)),
            _payment(amount="50.00", payee_uuid=str(first_unknown)),
            _payment(amount="50.00", payee_uuid=str(second_unknown)),
            _payment(amount="50.00", payee_uuid=str(first_unknown)),
        ],
    )

    response = await api_client.post("/v1/firm-payments", json=payload)

    assert response.status_code == 422
    assert response.json() == {
        "detail": {
            "code": "payee_not_found",
            "message": "One or more payee firms were not found",
            "missing_payee_uuids": [str(first_unknown), str(second_unknown)],
        }
    }
    assert await _balances(session_factory) == {payer.uuid: 100, known_payee.uuid: 0}
    assert await _payment_rows(session_factory) == []


async def test_malformed_json_is_sanitized(api_client, session_factory) -> None:
    response = await api_client.post(
        "/v1/firm-payments",
        content=b'{"payer_firm_uuid": ',
        headers={"content-type": "application/json"},
    )

    assert response.status_code == 422
    body = response.json()
    assert body["detail"]["code"] == "validation_error"
    assert body["detail"]["message"] == "Invalid request payload"
    assert body["detail"]["errors"][0]["type"] == "json_invalid"
    for error in body["detail"]["errors"]:
        assert set(error) == {"loc", "msg", "type"}

    async with session_factory() as session:
        assert await session.scalar(select(func.count()).select_from(Payment)) == 0


VALIDATION_CASES = [
    pytest.param(
        {
            **_base_payload(),
            "payments": [_payment(amount=1200.75)],
        },
        id="numeric-amount",
    ),
    pytest.param(
        {**_base_payload(), "payments": [_payment(amount="0")]},
        id="zero-amount",
    ),
    pytest.param(
        {**_base_payload(), "payments": [_payment(amount="1e3")]},
        id="exponent-amount",
    ),
    pytest.param(
        {"payments": [_payment()]},
        id="missing-payer",
    ),
    pytest.param(
        {**_base_payload(), "payments": []},
        id="empty-payments",
    ),
    pytest.param(
        {
            **_base_payload(),
            "payments": [_payment(amount="1.00") for _ in range(501)],
        },
        id="too-many-payments",
    ),
    pytest.param(
        {**_base_payload(), "payments": [{**_payment(), "description": "x" * 501}]},
        id="description-too-long",
    ),
    pytest.param(
        {**_base_payload(), "payments": [{**_payment(), "description": "a\x00b"}]},
        id="description-nul",
    ),
    pytest.param(
        {**_base_payload(), "unexpected": "value"},
        id="extra-root-field",
    ),
    pytest.param(
        {**_base_payload(), "payments": [{**_payment(), "note": "value"}]},
        id="extra-item-field",
    ),
    pytest.param(
        {**_base_payload(), "payments": [_payment(payee_uuid="not-a-uuid")]},
        id="invalid-uuid",
    ),
]


@pytest.mark.parametrize("payload", VALIDATION_CASES)
async def test_validation_errors_are_sanitized(payload, api_client, session_factory) -> None:
    response = await api_client.post("/v1/firm-payments", json=payload)

    assert response.status_code == 422
    body = response.json()
    assert body["detail"]["code"] == "validation_error"
    assert body["detail"]["message"] == "Invalid request payload"
    assert body["detail"]["errors"]

    for error in body["detail"]["errors"]:
        assert set(error) == {"loc", "msg", "type"}
        assert not error["msg"].startswith("Value error, ")

    assert '"input"' not in response.text
    assert '"ctx"' not in response.text
    assert '"url"' not in response.text
    assert '"doc_url"' not in response.text

    async with session_factory() as session:
        assert await session.scalar(select(func.count()).select_from(Payment)) == 0
        assert await session.scalar(select(func.count()).select_from(Firm)) == 0


async def test_unexpected_error_returns_constant_internal_error(
    api_app, make_firm, monkeypatch, caplog
) -> None:
    payer = await make_firm(balance_cents=100_000)
    payee = await make_firm(balance_cents=0)
    payload = _payload(payer.uuid, [_payment(amount="10.00", payee_uuid=str(payee.uuid))])

    async def explode(self, request) -> None:
        raise RuntimeError("sentinel boom marker")

    monkeypatch.setattr(BulkPaymentService, "execute", explode)

    transport = httpx.ASGITransport(app=api_app, raise_app_exceptions=False)
    with caplog.at_level(logging.ERROR):
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.post("/v1/firm-payments", json=payload)

    assert response.status_code == 500
    assert response.json() == build_internal_error_body()
    for forbidden in ("sentinel", "RuntimeError", "Traceback", "session factory"):
        assert forbidden not in response.text

    assert any("Unhandled exception" in record.getMessage() for record in caplog.records)
    assert any(record.exc_info for record in caplog.records)


async def test_two_requests_use_distinct_sessions_without_open_transactions(
    api_app, api_client, make_firm, session_factory
) -> None:
    payer = await make_firm(balance_cents=100_000)
    payee = await make_firm(balance_cents=100_000)
    payload = _payload(payer.uuid, [_payment(amount="10.00", payee_uuid=str(payee.uuid))])

    first = await api_client.post("/v1/firm-payments", json=payload)
    second = await api_client.post("/v1/firm-payments", json=payload)

    assert first.status_code == 201
    assert second.status_code == 201

    sessions = api_app.state.test_sessions
    assert len(sessions) == 2
    assert sessions[0] is not sessions[1]
    assert all(session.in_transaction() is False for session in sessions)
    assert await _balances(session_factory) == {
        payer.uuid: 98_000,
        payee.uuid: 102_000,
    }
    assert len(await _payment_rows(session_factory)) == 2


async def test_health_endpoint(api_client) -> None:
    response = await api_client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
