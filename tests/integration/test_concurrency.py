from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Collection
from uuid import UUID

import httpx
import pytest
from sqlalchemy import event, func, select, text
from sqlalchemy.exc import DBAPIError

from app.amounts import BIGINT_MAX
from app.models.firm import Firm
from app.models.payment import Payment
from app.repositories.firms import FirmsRepository
from app.repositories.payments import PaymentsRepository


def _payload(payer_uuid: UUID, payments: list[dict]) -> dict[str, object]:
    return {
        "payer_firm_uuid": str(payer_uuid),
        "payments": payments,
    }


def _payment(*, amount: str, payee_uuid: UUID, description: str) -> dict:
    return {
        "amount": amount,
        "payee_firm_uuid": str(payee_uuid),
        "description": description,
    }


async def _balances(session_factory) -> dict[UUID, int]:
    async with session_factory() as session:
        firms = (await session.scalars(select(Firm))).all()

    return {firm.uuid: firm.balance_cents for firm in firms}


async def _payment_rows(session_factory) -> list[Payment]:
    async with session_factory() as session:
        return list((await session.scalars(select(Payment).order_by(Payment.id))).all())


def _install_lock_barrier(
    monkeypatch: pytest.MonkeyPatch,
    barrier: asyncio.Barrier,
    *,
    timeout: float = 5.0,
) -> list[int]:
    pids: list[int] = []
    original = FirmsRepository.lock_by_uuids

    async def wrapped(
        self: FirmsRepository,
        firm_uuids: Collection[UUID],
    ) -> dict[UUID, Firm]:
        pid = await self._session.scalar(text("SELECT pg_backend_pid()"))
        assert pid is not None
        pids.append(pid)
        try:
            await asyncio.wait_for(barrier.wait(), timeout=timeout)
        except BaseException:
            await barrier.abort()
            raise
        return await original(self, firm_uuids)

    monkeypatch.setattr(FirmsRepository, "lock_by_uuids", wrapped)
    return pids


async def _post_with_barrier_guard(
    make_api_client: Callable[..., httpx.AsyncClient],
    payload: dict[str, object],
    barrier: asyncio.Barrier,
) -> httpx.Response:
    try:
        async with make_api_client() as client:
            return await client.post("/v1/firm-payments", json=payload)
    finally:
        if barrier.n_waiting > 0:
            await barrier.abort()


async def test_concurrent_overdraft_requests_allow_exactly_one_winner(
    make_firm, make_api_client, session_factory, api_app, monkeypatch
) -> None:
    payer = await make_firm(balance_cents=100_000)
    payee_b = await make_firm(balance_cents=0)
    payee_c = await make_firm(balance_cents=0)
    payload_b = _payload(
        payer.uuid,
        [
            _payment(
                amount="700.00",
                payee_uuid=payee_b.uuid,
                description="Concurrent payment to B",
            )
        ],
    )
    payload_c = _payload(
        payer.uuid,
        [
            _payment(
                amount="600.00",
                payee_uuid=payee_c.uuid,
                description="Concurrent payment to C",
            )
        ],
    )

    barrier = asyncio.Barrier(2)
    pids = _install_lock_barrier(monkeypatch, barrier)

    responses = await asyncio.gather(
        _post_with_barrier_guard(make_api_client, payload_b, barrier),
        _post_with_barrier_guard(make_api_client, payload_c, barrier),
    )

    assert len(pids) == 2
    assert len(set(pids)) == 2

    sessions = api_app.state.test_sessions
    assert len(sessions) == 2
    assert sessions[0] is not sessions[1]

    assert sorted(response.status_code for response in responses) == [201, 422]

    winner = next(response for response in responses if response.status_code == 201)
    loser = next(response for response in responses if response.status_code == 422)
    winner_body = winner.json()
    winner_amount = winner_body["total_amount_cents"]
    assert winner_amount in (70_000, 60_000)
    loser_amount = 130_000 - winner_amount
    winner_payee = payee_b if winner_amount == 70_000 else payee_c
    loser_payee = payee_c if winner_amount == 70_000 else payee_b
    winner_description = (
        "Concurrent payment to B" if winner_amount == 70_000 else "Concurrent payment to C"
    )

    assert winner_body == {
        "status": "created",
        "total_amount_cents": winner_amount,
        "payments_created": 1,
    }
    assert loser.json() == {
        "detail": {
            "code": "insufficient_funds",
            "message": "Insufficient balance",
            "required_cents": loser_amount,
            "available_cents": 100_000 - winner_amount,
        }
    }

    balances = await _balances(session_factory)
    assert balances[payer.uuid] == 100_000 - winner_amount
    assert balances[winner_payee.uuid] == winner_amount
    assert balances[loser_payee.uuid] == 0
    assert all(balance >= 0 for balance in balances.values())

    rows = await _payment_rows(session_factory)
    assert [
        (row.payer_firm_id, row.payee_firm_id, row.amount_cents, row.description) for row in rows
    ] == [(payer.id, winner_payee.id, winner_amount, winner_description)]


async def test_concurrent_opposite_direction_transfers_succeed_without_deadlock(
    make_firm, make_api_client, session_factory, api_app, monkeypatch
) -> None:
    first = await make_firm(name="Firm A", balance_cents=100_000)
    second = await make_firm(name="Firm B", balance_cents=100_000)
    first_to_second = _payload(
        first.uuid,
        [
            _payment(
                amount="300.00",
                payee_uuid=second.uuid,
                description="A pays B",
            )
        ],
    )
    second_to_first = _payload(
        second.uuid,
        [
            _payment(
                amount="200.00",
                payee_uuid=first.uuid,
                description="B pays A",
            )
        ],
    )

    barrier = asyncio.Barrier(2)
    pids = _install_lock_barrier(monkeypatch, barrier)

    responses = await asyncio.gather(
        _post_with_barrier_guard(make_api_client, first_to_second, barrier),
        _post_with_barrier_guard(make_api_client, second_to_first, barrier),
    )

    assert len(pids) == 2
    assert len(set(pids)) == 2
    sessions = api_app.state.test_sessions
    assert len(sessions) == 2
    assert sessions[0] is not sessions[1]

    assert [response.status_code for response in responses] == [201, 201]
    assert responses[0].json() == {
        "status": "created",
        "total_amount_cents": 30_000,
        "payments_created": 1,
    }
    assert responses[1].json() == {
        "status": "created",
        "total_amount_cents": 20_000,
        "payments_created": 1,
    }

    assert await _balances(session_factory) == {
        first.uuid: 90_000,
        second.uuid: 110_000,
    }
    rows = await _payment_rows(session_factory)
    assert sorted(
        (row.payer_firm_id, row.payee_firm_id, row.amount_cents, row.description) for row in rows
    ) == sorted(
        [
            (first.id, second.id, 30_000, "A pays B"),
            (second.id, first.id, 20_000, "B pays A"),
        ]
    )


async def test_payment_insert_failure_rolls_back_balance_updates_and_partial_rows_over_http(
    make_firm, make_api_client, session_factory, monkeypatch, caplog
) -> None:
    payer = await make_firm(balance_cents=100_000)
    payee_b = await make_firm(balance_cents=20_000)
    payee_c = await make_firm(balance_cents=5_000)
    payload = _payload(
        payer.uuid,
        [
            _payment(
                amount="300.00",
                payee_uuid=payee_b.uuid,
                description="Payment to B",
            ),
            _payment(
                amount="200.00",
                payee_uuid=payee_c.uuid,
                description="Payment to C",
            ),
        ],
    )
    proof: dict[str, object] = {}
    original = PaymentsRepository.create_many

    async def failing_create_many(self, records) -> list[int]:
        assert self._session.in_transaction() is True
        partial_ids = await original(self, records[:1])
        rows = (await self._session.execute(select(Firm.uuid, Firm.balance_cents))).all()
        balances = {firm_uuid: balance_cents for firm_uuid, balance_cents in rows}
        payment_count = await self._session.scalar(select(func.count()).select_from(Payment))

        proof["balances"] = balances
        proof["payment_count"] = payment_count
        proof["partial_ids"] = partial_ids

        assert balances == {
            payer.uuid: 50_000,
            payee_b.uuid: 50_000,
            payee_c.uuid: 25_000,
        }
        assert payment_count == 1
        raise RuntimeError("forced payment insert failure")

    monkeypatch.setattr(PaymentsRepository, "create_many", failing_create_many)

    with caplog.at_level(logging.ERROR):
        async with make_api_client(raise_app_exceptions=False) as client:
            response = await client.post("/v1/firm-payments", json=payload)

    assert response.status_code == 500
    assert response.json() == {
        "detail": {
            "code": "internal_error",
            "message": "Internal server error",
        }
    }
    assert "forced payment insert failure" not in response.text
    assert "RuntimeError" not in response.text
    assert any("Unhandled exception" in record.getMessage() for record in caplog.records)
    assert any(record.exc_info for record in caplog.records)

    assert proof["balances"] == {
        payer.uuid: 50_000,
        payee_b.uuid: 50_000,
        payee_c.uuid: 25_000,
    }
    assert proof["payment_count"] == 1
    assert len(proof["partial_ids"]) == 1

    assert await _balances(session_factory) == {
        payer.uuid: 100_000,
        payee_b.uuid: 20_000,
        payee_c.uuid: 5_000,
    }
    assert await _payment_rows(session_factory) == []


async def test_bigint_overflow_rolls_back_payer_debit_over_http(
    make_firm, make_api_client, db_engine, session_factory, caplog
) -> None:
    payer = await make_firm(balance_cents=100_000)
    payee = await make_firm(balance_cents=BIGINT_MAX - 10)
    assert payer.id < payee.id

    payload = _payload(
        payer.uuid,
        [
            _payment(
                amount="1.00",
                payee_uuid=payee.uuid,
                description="Overflowing credit",
            )
        ],
    )
    attempted_updates: list[str] = []
    succeeded_updates: list[str] = []

    def before_cursor_execute(conn, cursor, statement, parameters, context, executemany) -> None:
        normalized = " ".join(statement.split()).upper()
        if normalized.startswith("UPDATE FIRMS"):
            attempted_updates.append(normalized)

    def after_cursor_execute(conn, cursor, statement, parameters, context, executemany) -> None:
        normalized = " ".join(statement.split()).upper()
        if normalized.startswith("UPDATE FIRMS"):
            succeeded_updates.append(normalized)

    event.listen(db_engine.sync_engine, "before_cursor_execute", before_cursor_execute)
    event.listen(db_engine.sync_engine, "after_cursor_execute", after_cursor_execute)
    try:
        with caplog.at_level(logging.ERROR):
            async with make_api_client(raise_app_exceptions=False) as client:
                response = await client.post("/v1/firm-payments", json=payload)
    finally:
        event.remove(db_engine.sync_engine, "before_cursor_execute", before_cursor_execute)
        event.remove(db_engine.sync_engine, "after_cursor_execute", after_cursor_execute)

    assert len(attempted_updates) == 2
    assert len(succeeded_updates) == 1

    assert response.status_code == 500
    assert response.json() == {
        "detail": {
            "code": "internal_error",
            "message": "Internal server error",
        }
    }
    for forbidden in ("bigint", "out of range", "DataError", "NumericValueOutOfRange"):
        assert forbidden not in response.text

    error_records = [
        record for record in caplog.records if "Unhandled exception" in record.getMessage()
    ]
    assert error_records
    assert any(
        record.exc_info and isinstance(record.exc_info[1], DBAPIError) for record in error_records
    )

    assert await _balances(session_factory) == {
        payer.uuid: 100_000,
        payee.uuid: BIGINT_MAX - 10,
    }
    assert await _payment_rows(session_factory) == []
