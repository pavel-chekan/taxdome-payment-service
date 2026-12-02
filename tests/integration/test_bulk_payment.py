from __future__ import annotations

from uuid import UUID, uuid4

import pytest
from sqlalchemy import event, select
from sqlalchemy.exc import InvalidRequestError

from app.api.schemas.payments import BulkPaymentRequest
from app.exceptions import (
    InsufficientFundsError,
    PayeeNotFoundError,
    PayerNotFoundError,
)
from app.models.firm import Firm
from app.models.payment import Payment
from app.repositories.payments import PaymentsRepository
from app.services import BulkPaymentResult, BulkPaymentService


def _request(payer_uuid: UUID, payments: list[dict[str, object]]) -> BulkPaymentRequest:
    return BulkPaymentRequest.model_validate(
        {
            "payer_firm_uuid": str(payer_uuid),
            "payments": payments,
        }
    )


async def _balances(session_factory) -> dict[UUID, int]:
    async with session_factory() as session:
        firms = (await session.scalars(select(Firm))).all()

    return {firm.uuid: firm.balance_cents for firm in firms}


async def _payment_rows(session_factory) -> list[Payment]:
    async with session_factory() as session:
        return list((await session.scalars(select(Payment).order_by(Payment.id))).all())


async def test_challenge_sample_payments(challenge_firms, db_session, session_factory) -> None:
    pinecrest = challenge_firms.pinecrest
    lopez = challenge_firms.lopez
    nair = challenge_firms.nair
    request = _request(
        pinecrest.uuid,
        [
            {
                "amount": "6250",
                "payee_firm_uuid": str(nair.uuid),
                "description": "Overflow returns, August 2026",
            },
            {
                "amount": "5800.5",
                "payee_firm_uuid": str(nair.uuid),
                "description": "Amended returns, August 2026",
            },
            {
                "amount": "1200.75",
                "payee_firm_uuid": str(lopez.uuid),
                "description": "Bookkeeping cleanup, 3 clients",
            },
        ],
    )

    result = await BulkPaymentService(db_session).execute(request)

    assert result == BulkPaymentResult(total_amount_cents=1_325_125, payments_created=3)
    assert db_session.in_transaction() is False
    assert await _balances(session_factory) == {
        pinecrest.uuid: 3_674_875,
        lopez.uuid: 170_075,
        nair.uuid: 1_405_050,
    }

    rows = await _payment_rows(session_factory)
    assert [
        (row.payer_firm_id, row.payee_firm_id, row.amount_cents, row.description) for row in rows
    ] == [
        (pinecrest.id, nair.id, 625_000, "Overflow returns, August 2026"),
        (pinecrest.id, nair.id, 580_050, "Amended returns, August 2026"),
        (pinecrest.id, lopez.id, 120_075, "Bookkeeping cleanup, 3 clients"),
    ]


async def test_duplicate_payee_creates_one_row_per_entry(
    challenge_firms, db_session, session_factory
) -> None:
    pinecrest = challenge_firms.pinecrest
    lopez = challenge_firms.lopez
    nair = challenge_firms.nair
    request = _request(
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
            {
                "amount": "500.50",
                "payee_firm_uuid": str(nair.uuid),
            },
        ],
    )

    result = await BulkPaymentService(db_session).execute(request)

    assert result == BulkPaymentResult(total_amount_cents=200_125, payments_created=3)
    assert db_session.in_transaction() is False
    assert await _balances(session_factory) == {
        pinecrest.uuid: 4_799_875,
        lopez.uuid: 170_075,
        nair.uuid: 280_050,
    }

    rows = await _payment_rows(session_factory)
    assert [(row.payee_firm_id, row.amount_cents, row.description) for row in rows] == [
        (lopez.id, 120_075, "Bookkeeping cleanup, 3 clients"),
        (nair.id, 30_000, "Referral fee, 2 clients"),
        (nair.id, 50_050, ""),
    ]


async def test_exact_balance_drains_payer_to_zero(make_firm, db_session, session_factory) -> None:
    payer = await make_firm(balance_cents=10_000)
    payee = await make_firm(balance_cents=500)
    request = _request(
        payer.uuid,
        [{"amount": "100.00", "payee_firm_uuid": str(payee.uuid)}],
    )

    result = await BulkPaymentService(db_session).execute(request)

    assert result == BulkPaymentResult(total_amount_cents=10_000, payments_created=1)
    assert db_session.in_transaction() is False
    assert await _balances(session_factory) == {payer.uuid: 0, payee.uuid: 10_500}

    rows = await _payment_rows(session_factory)
    assert [(row.payer_firm_id, row.payee_firm_id, row.amount_cents) for row in rows] == [
        (payer.id, payee.id, 10_000)
    ]


async def test_insufficient_funds_changes_nothing(make_firm, db_session, session_factory) -> None:
    payer = await make_firm(balance_cents=100_000)
    first_payee = await make_firm(balance_cents=50_000)
    second_payee = await make_firm(balance_cents=20_000)
    request = _request(
        payer.uuid,
        [
            {"amount": "800.00", "payee_firm_uuid": str(first_payee.uuid)},
            {"amount": "200.01", "payee_firm_uuid": str(second_payee.uuid)},
        ],
    )

    with pytest.raises(InsufficientFundsError) as exc_info:
        await BulkPaymentService(db_session).execute(request)

    error = exc_info.value
    assert error.payer_firm_uuid == payer.uuid
    assert error.required_cents == 100_001
    assert error.available_cents == 100_000
    assert db_session.in_transaction() is False
    assert await _balances(session_factory) == {
        payer.uuid: 100_000,
        first_payee.uuid: 50_000,
        second_payee.uuid: 20_000,
    }
    assert await _payment_rows(session_factory) == []


async def test_unknown_payer_changes_nothing(make_firm, db_session, session_factory) -> None:
    payee = await make_firm(balance_cents=0)
    unknown_payer_uuid = uuid4()
    request = _request(
        unknown_payer_uuid,
        [{"amount": "10.00", "payee_firm_uuid": str(payee.uuid)}],
    )

    with pytest.raises(PayerNotFoundError) as exc_info:
        await BulkPaymentService(db_session).execute(request)

    assert exc_info.value.payer_firm_uuid == unknown_payer_uuid
    assert db_session.in_transaction() is False
    assert await _balances(session_factory) == {payee.uuid: 0}
    assert await _payment_rows(session_factory) == []


@pytest.mark.parametrize("self_payment", [False, True])
async def test_unknown_payer_precedes_unknown_payees(
    make_firm, db_session, session_factory, self_payment
) -> None:
    known_payee = await make_firm(balance_cents=0)
    unknown_payer_uuid = uuid4()
    if self_payment:
        payments = [
            {"amount": "10.00", "payee_firm_uuid": str(unknown_payer_uuid)},
        ]
    else:
        payments = [
            {"amount": "10.00", "payee_firm_uuid": str(known_payee.uuid)},
            {"amount": "10.00", "payee_firm_uuid": str(uuid4())},
        ]
    request = _request(unknown_payer_uuid, payments)

    with pytest.raises(PayerNotFoundError) as exc_info:
        await BulkPaymentService(db_session).execute(request)

    assert exc_info.value.payer_firm_uuid == unknown_payer_uuid
    assert db_session.in_transaction() is False
    assert await _balances(session_factory) == {known_payee.uuid: 0}
    assert await _payment_rows(session_factory) == []


async def test_unknown_payees_precede_funds_check(make_firm, db_session, session_factory) -> None:
    payer = await make_firm(balance_cents=100)
    known_payee = await make_firm(balance_cents=0)
    first_unknown = uuid4()
    second_unknown = uuid4()
    request = _request(
        payer.uuid,
        [
            {"amount": "50.00", "payee_firm_uuid": str(known_payee.uuid)},
            {"amount": "50.00", "payee_firm_uuid": str(first_unknown)},
            {"amount": "50.00", "payee_firm_uuid": str(second_unknown)},
            {"amount": "50.00", "payee_firm_uuid": str(first_unknown)},
        ],
    )

    with pytest.raises(PayeeNotFoundError) as exc_info:
        await BulkPaymentService(db_session).execute(request)

    assert exc_info.value.missing_payee_uuids == (first_unknown, second_unknown)
    assert db_session.in_transaction() is False
    assert await _balances(session_factory) == {payer.uuid: 100, known_payee.uuid: 0}
    assert await _payment_rows(session_factory) == []


async def test_self_payment_net_zero_skips_firm_updates(
    make_firm, db_engine, db_session, session_factory
) -> None:
    firm = await make_firm(balance_cents=50_000)
    captured_sql: list[str] = []

    def capture_sql(conn, cursor, statement, parameters, context, executemany) -> None:
        captured_sql.append(statement)

    request = _request(
        firm.uuid,
        [{"amount": "100.00", "payee_firm_uuid": str(firm.uuid)}],
    )

    event.listen(db_engine.sync_engine, "before_cursor_execute", capture_sql)
    try:
        result = await BulkPaymentService(db_session).execute(request)
    finally:
        event.remove(db_engine.sync_engine, "before_cursor_execute", capture_sql)

    assert result == BulkPaymentResult(total_amount_cents=10_000, payments_created=1)
    assert db_session.in_transaction() is False
    firm_updates = [
        statement
        for statement in captured_sql
        if " ".join(statement.split()).upper().startswith("UPDATE FIRMS")
    ]
    assert firm_updates == []
    assert await _balances(session_factory) == {firm.uuid: 50_000}
    assert len(await _payment_rows(session_factory)) == 1


@pytest.mark.parametrize("case", ["self_overdraft", "self_plus_other"])
async def test_self_payment_uses_gross_amount_for_funds_check(
    make_firm, db_session, session_factory, case
) -> None:
    payer = await make_firm(balance_cents=50_000)
    other = await make_firm(balance_cents=0)
    if case == "self_overdraft":
        payments = [
            {"amount": "500.01", "payee_firm_uuid": str(payer.uuid)},
        ]
        expected_required = 50_001
    else:
        payments = [
            {"amount": "300.00", "payee_firm_uuid": str(payer.uuid)},
            {"amount": "300.00", "payee_firm_uuid": str(other.uuid)},
        ]
        expected_required = 60_000
    request = _request(payer.uuid, payments)

    with pytest.raises(InsufficientFundsError) as exc_info:
        await BulkPaymentService(db_session).execute(request)

    assert exc_info.value.required_cents == expected_required
    assert exc_info.value.available_cents == 50_000
    assert db_session.in_transaction() is False
    assert await _balances(session_factory) == {payer.uuid: 50_000, other.uuid: 0}
    assert await _payment_rows(session_factory) == []


async def test_mixed_duplicates_and_self_payment(make_firm, db_session, session_factory) -> None:
    payer = await make_firm(balance_cents=100_000)
    payee = await make_firm(balance_cents=20_000)
    request = _request(
        payer.uuid,
        [
            {"amount": "250", "payee_firm_uuid": str(payer.uuid), "description": "self-1"},
            {"amount": "100.50", "payee_firm_uuid": str(payee.uuid), "description": "to-b-1"},
            {"amount": "49.50", "payee_firm_uuid": str(payee.uuid), "description": "to-b-2"},
            {"amount": "100", "payee_firm_uuid": str(payer.uuid), "description": "self-2"},
        ],
    )

    result = await BulkPaymentService(db_session).execute(request)

    assert result == BulkPaymentResult(total_amount_cents=50_000, payments_created=4)
    assert db_session.in_transaction() is False
    assert await _balances(session_factory) == {payer.uuid: 85_000, payee.uuid: 35_000}

    rows = await _payment_rows(session_factory)
    assert [
        (row.payer_firm_id, row.payee_firm_id, row.amount_cents, row.description) for row in rows
    ] == [
        (payer.id, payer.id, 25_000, "self-1"),
        (payer.id, payee.id, 10_050, "to-b-1"),
        (payer.id, payee.id, 4_950, "to-b-2"),
        (payer.id, payer.id, 10_000, "self-2"),
    ]


async def test_create_many_failure_rolls_back_balance_updates(
    monkeypatch, make_firm, db_session, session_factory
) -> None:
    payer = await make_firm(balance_cents=100_000)
    payee = await make_firm(balance_cents=0)
    request = _request(
        payer.uuid,
        [{"amount": "500.00", "payee_firm_uuid": str(payee.uuid)}],
    )

    async def fail_create_many(self, records: object) -> list[int]:
        raise RuntimeError("forced create_many failure")

    monkeypatch.setattr(PaymentsRepository, "create_many", fail_create_many)

    with pytest.raises(RuntimeError, match="forced create_many failure"):
        await BulkPaymentService(db_session).execute(request)

    assert db_session.in_transaction() is False
    assert await _balances(session_factory) == {payer.uuid: 100_000, payee.uuid: 0}
    assert await _payment_rows(session_factory) == []


async def test_execute_rejects_existing_transaction(make_firm, db_session, session_factory) -> None:
    payer = await make_firm(balance_cents=100_000)
    payee = await make_firm(balance_cents=0)
    request = _request(
        payer.uuid,
        [{"amount": "500.00", "payee_firm_uuid": str(payee.uuid)}],
    )

    with pytest.raises(InvalidRequestError):
        async with db_session.begin():
            await BulkPaymentService(db_session).execute(request)

    assert db_session.in_transaction() is False
    assert await _balances(session_factory) == {payer.uuid: 100_000, payee.uuid: 0}
    assert await _payment_rows(session_factory) == []


async def test_stale_identity_map_is_refreshed_before_funds_check(
    make_firm, db_session, session_factory
) -> None:
    payer = await make_firm(balance_cents=100_000)
    payee = await make_firm(balance_cents=0)
    loaded = await db_session.get(Firm, payer.id)
    assert loaded.balance_cents == 100_000
    await db_session.commit()

    async with session_factory() as other_session, other_session.begin():
        stored = await other_session.get(Firm, payer.id)
        stored.balance_cents = 40_000

    request = _request(
        payer.uuid,
        [{"amount": "500.00", "payee_firm_uuid": str(payee.uuid)}],
    )

    with pytest.raises(InsufficientFundsError) as exc_info:
        await BulkPaymentService(db_session).execute(request)

    assert exc_info.value.required_cents == 50_000
    assert exc_info.value.available_cents == 40_000
    assert db_session.in_transaction() is False
    assert await _balances(session_factory) == {payer.uuid: 40_000, payee.uuid: 0}
    assert await _payment_rows(session_factory) == []
