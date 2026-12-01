from __future__ import annotations

from uuid import UUID, uuid4

import pytest
from sqlalchemy import delete, event, func, select, text
from sqlalchemy.exc import DBAPIError, IntegrityError

from app.models.firm import Firm
from app.models.payment import Payment
from app.repositories.firms import (
    FirmsRepository,
    MissingFirms,
    find_missing_firm_uuids,
)
from app.repositories.payments import NewPaymentRecord, PaymentsRepository

PINECREST_UUID = UUID("3f1c9a2e-7b4d-4c1e-9a55-2d8e6f0b7c41")
LOPEZ_UUID = UUID("8b2e4c71-0d3a-4f6e-b1c9-5a7d2e9f4c10")
NAIR_UUID = UUID("e5f18b3c-2a9d-4c07-8e6b-1d4a7f9c3b25")


def _assert_pg_error(exc: IntegrityError, sqlstate: str, constraint: str) -> None:
    assert getattr(exc.orig, "sqlstate", None) == sqlstate
    assert constraint in str(exc.orig)


async def test_challenge_firms_are_canonical(challenge_firms, session_factory) -> None:
    expected = [
        (1, "Pinecrest CPA Group", 5_000_000, PINECREST_UUID),
        (2, "Lopez Bookkeeping", 50_000, LOPEZ_UUID),
        (3, "Nair Tax Services", 200_000, NAIR_UUID),
    ]

    detached = [
        (
            challenge_firms.pinecrest.id,
            challenge_firms.pinecrest.name,
            challenge_firms.pinecrest.balance_cents,
            challenge_firms.pinecrest.uuid,
        ),
        (
            challenge_firms.lopez.id,
            challenge_firms.lopez.name,
            challenge_firms.lopez.balance_cents,
            challenge_firms.lopez.uuid,
        ),
        (
            challenge_firms.nair.id,
            challenge_firms.nair.name,
            challenge_firms.nair.balance_cents,
            challenge_firms.nair.uuid,
        ),
    ]
    assert detached == expected

    async with session_factory() as session:
        firms = (await session.scalars(select(Firm).order_by(Firm.id))).all()

    assert [(firm.id, firm.name, firm.balance_cents, firm.uuid) for firm in firms] == expected


async def test_lock_by_uuids_returns_firms_in_ascending_id_order(make_firm, db_session) -> None:
    first = await make_firm(
        name="First",
        firm_uuid=UUID("ffffffff-0000-4000-8000-000000000001"),
    )
    second = await make_firm(
        name="Second",
        firm_uuid=UUID("88888888-0000-4000-8000-000000000002"),
    )
    third = await make_firm(
        name="Third",
        firm_uuid=UUID("00000000-0000-4000-8000-000000000003"),
    )

    assert [first.id, second.id, third.id] == [1, 2, 3]
    assert sorted([first.uuid, second.uuid, third.uuid]) == [
        third.uuid,
        second.uuid,
        first.uuid,
    ]

    repository = FirmsRepository(db_session)
    locked = await repository.lock_by_uuids([third.uuid, first.uuid, second.uuid])

    assert list(locked) == [first.uuid, second.uuid, third.uuid]
    assert [firm.id for firm in locked.values()] == [1, 2, 3]
    assert await repository.lock_by_uuids([]) == {}


async def test_lock_by_uuids_refreshes_stale_identity_map(make_firm, session_factory) -> None:
    firm = await make_firm(balance_cents=100_000)

    async with session_factory() as session_a:
        loaded = await session_a.get(Firm, firm.id)
        assert loaded is not None
        assert loaded.balance_cents == 100_000

        async with session_factory() as session_b, session_b.begin():
            stored = await session_b.get(Firm, firm.id)
            stored.balance_cents = 250_000

        locked = await FirmsRepository(session_a).lock_by_uuids([firm.uuid])
        refreshed = locked[firm.uuid]

        assert refreshed is loaded
        assert refreshed.balance_cents == 250_000
        assert loaded.balance_cents == 250_000


async def test_lock_by_uuids_holds_postgres_row_locks_and_uses_order_by_for_update(
    challenge_firms, db_engine, session_factory
) -> None:
    pinecrest = challenge_firms.pinecrest
    lopez = challenge_firms.lopez
    nair = challenge_firms.nair
    captured_sql: list[str] = []

    def capture_sql(
        conn: object,
        cursor: object,
        statement: str,
        parameters: object,
        context: object,
        executemany: bool,
    ) -> None:
        captured_sql.append(statement)

    async def try_lock(firm_id: int) -> None:
        async with session_factory() as session:
            await session.execute(
                text("SELECT id FROM firms WHERE id = :id FOR UPDATE NOWAIT"),
                {"id": firm_id},
            )
            await session.rollback()

    event.listen(db_engine.sync_engine, "before_cursor_execute", capture_sql)
    try:
        async with session_factory() as session_a, session_a.begin():
            locked = await FirmsRepository(session_a).lock_by_uuids([lopez.uuid, pinecrest.uuid])
            assert [firm.id for firm in locked.values()] == [pinecrest.id, lopez.id]

            for firm_id in (pinecrest.id, lopez.id):
                with pytest.raises(DBAPIError) as exc_info:
                    await try_lock(firm_id)
                assert getattr(exc_info.value.orig, "sqlstate", None) == "55P03"

            await try_lock(nair.id)

        for firm_id in (pinecrest.id, lopez.id, nair.id):
            await try_lock(firm_id)
    finally:
        event.remove(db_engine.sync_engine, "before_cursor_execute", capture_sql)

    candidates = [
        statement
        for statement in captured_sql
        if "FROM firms" in statement and "ORDER BY" in statement.upper()
    ]
    assert candidates, captured_sql
    normalized = " ".join(candidates[-1].upper().split())
    assert "ORDER BY FIRMS.ID ASC" in normalized
    assert normalized.index("ORDER BY FIRMS.ID ASC") < normalized.index("FOR UPDATE")


def test_find_missing_firm_uuids() -> None:
    pinecrest = Firm(id=1, name="Pinecrest", balance_cents=1, uuid=PINECREST_UUID)
    lopez = Firm(id=2, name="Lopez", balance_cents=1, uuid=LOPEZ_UUID)
    found = {pinecrest.uuid: pinecrest, lopez.uuid: lopez}

    assert find_missing_firm_uuids(
        found_by_uuid=found,
        payer_uuid=pinecrest.uuid,
        payee_uuids=[lopez.uuid],
    ) == MissingFirms(payer_missing=False, missing_payee_uuids=())

    missing_payer = find_missing_firm_uuids(
        found_by_uuid=found,
        payer_uuid=uuid4(),
        payee_uuids=[lopez.uuid],
    )
    assert missing_payer.payer_missing is True
    assert missing_payer.missing_payee_uuids == ()
    assert missing_payer.has_missing is True

    first_unknown = uuid4()
    second_unknown = uuid4()
    duplicate_missing = find_missing_firm_uuids(
        found_by_uuid=found,
        payer_uuid=pinecrest.uuid,
        payee_uuids=[first_unknown, second_unknown, first_unknown, second_unknown],
    )
    assert duplicate_missing.missing_payee_uuids == (first_unknown, second_unknown)

    self_payment_missing = find_missing_firm_uuids(
        found_by_uuid=found,
        payer_uuid=first_unknown,
        payee_uuids=[first_unknown],
    )
    assert self_payment_missing == MissingFirms(True, (first_unknown,))

    assert MissingFirms(payer_missing=False, missing_payee_uuids=()).has_missing is False


async def test_find_missing_firm_uuids_after_partial_lock(challenge_firms, db_session) -> None:
    unknown_uuid = uuid4()
    repository = FirmsRepository(db_session)

    found = await repository.lock_by_uuids(
        [
            challenge_firms.pinecrest.uuid,
            challenge_firms.lopez.uuid,
            unknown_uuid,
        ]
    )
    missing = find_missing_firm_uuids(
        found_by_uuid=found,
        payer_uuid=challenge_firms.pinecrest.uuid,
        payee_uuids=[challenge_firms.lopez.uuid, unknown_uuid],
    )

    assert missing == MissingFirms(
        payer_missing=False,
        missing_payee_uuids=(unknown_uuid,),
    )


async def test_apply_balance_deltas_updates_locked_and_persisted(
    challenge_firms, db_session, session_factory
) -> None:
    pinecrest = challenge_firms.pinecrest
    lopez = challenge_firms.lopez
    nair = challenge_firms.nair

    async with db_session.begin():
        repository = FirmsRepository(db_session)
        locked = await repository.lock_by_uuids([pinecrest.uuid, lopez.uuid, nair.uuid])
        await repository.apply_balance_deltas(
            {
                pinecrest.id: -150_075,
                lopez.id: 120_075,
                nair.id: 30_000,
            }
        )

        assert locked[pinecrest.uuid].balance_cents == 4_849_925
        assert locked[lopez.uuid].balance_cents == 170_075
        assert locked[nair.uuid].balance_cents == 230_000

    async with session_factory() as session:
        persisted = {
            firm.uuid: firm.balance_cents for firm in (await session.scalars(select(Firm))).all()
        }

    assert persisted == {
        pinecrest.uuid: 4_849_925,
        lopez.uuid: 170_075,
        nair.uuid: 230_000,
    }


async def test_apply_balance_deltas_zero_and_empty_are_noops(make_firm, session_factory) -> None:
    firm = await make_firm(balance_cents=100_000)

    async with session_factory() as session, session.begin():
        repository = FirmsRepository(session)
        await repository.apply_balance_deltas({})
        await repository.apply_balance_deltas({firm.id: 0})

    async with session_factory() as session:
        persisted = await session.get(Firm, firm.id)

    assert persisted is not None
    assert persisted.balance_cents == 100_000


async def test_apply_balance_deltas_unknown_id_raises(db_session) -> None:
    with pytest.raises(LookupError, match="Firm with id=999999 not found"):
        async with db_session.begin():
            await FirmsRepository(db_session).apply_balance_deltas({999_999: 10})


@pytest.mark.parametrize("deltas", [{1: True}, {True: 1}])
async def test_apply_balance_deltas_rejects_bool(db_session, deltas) -> None:
    with pytest.raises(TypeError):
        async with db_session.begin():
            await FirmsRepository(db_session).apply_balance_deltas(deltas)


async def test_create_many_preserves_order_and_duplicates(
    challenge_firms, db_session, session_factory
) -> None:
    pinecrest = challenge_firms.pinecrest
    lopez = challenge_firms.lopez
    nair = challenge_firms.nair
    records = [
        NewPaymentRecord(
            payer_firm_id=pinecrest.id,
            payee_firm_id=lopez.id,
            amount_cents=100,
            description="first",
        ),
        NewPaymentRecord(
            payer_firm_id=pinecrest.id,
            payee_firm_id=lopez.id,
            amount_cents=200,
            description="second",
        ),
        NewPaymentRecord(
            payer_firm_id=pinecrest.id,
            payee_firm_id=pinecrest.id,
            amount_cents=300,
            description="self-payment",
        ),
        NewPaymentRecord(
            payer_firm_id=nair.id,
            payee_firm_id=pinecrest.id,
            amount_cents=400,
            description="third",
        ),
    ]

    async with db_session.begin():
        repository = PaymentsRepository(db_session)
        payment_ids = await repository.create_many(records)
        assert await repository.create_many([]) == []

    assert len(payment_ids) == 4
    assert payment_ids == sorted(payment_ids)
    assert len(set(payment_ids)) == 4

    async with session_factory() as session:
        rows = (await session.scalars(select(Payment).order_by(Payment.id))).all()

    assert [
        (row.payer_firm_id, row.payee_firm_id, row.amount_cents, row.description) for row in rows
    ] == [
        (
            record.payer_firm_id,
            record.payee_firm_id,
            record.amount_cents,
            record.description,
        )
        for record in records
    ]


async def test_repository_mutations_are_not_committed(make_firm, session_factory) -> None:
    firm = await make_firm(balance_cents=100_000)
    record = NewPaymentRecord(
        payer_firm_id=firm.id,
        payee_firm_id=firm.id,
        amount_cents=1_000,
        description="uncommitted",
    )

    async with session_factory() as session_a:
        with pytest.raises(RuntimeError, match="forced rollback"):
            async with session_a.begin():
                firms_repository = FirmsRepository(session_a)
                locked = await firms_repository.lock_by_uuids([firm.uuid])
                await firms_repository.apply_balance_deltas({firm.id: -1_000})
                await PaymentsRepository(session_a).create_many([record])

                assert locked[firm.uuid].balance_cents == 99_000

                async with session_factory() as session_b:
                    visible = await session_b.get(Firm, firm.id)
                    assert visible is not None
                    assert visible.balance_cents == 100_000
                    payment_count = await session_b.scalar(
                        select(func.count()).select_from(Payment)
                    )
                    assert payment_count == 0

                raise RuntimeError("forced rollback")

    async with session_factory() as session:
        persisted = await session.get(Firm, firm.id)
        payment_count = await session.scalar(select(func.count()).select_from(Payment))

    assert persisted is not None
    assert persisted.balance_cents == 100_000
    assert payment_count == 0


async def test_negative_balance_constraint(make_firm, session_factory) -> None:
    firm = await make_firm(balance_cents=100)

    with pytest.raises(IntegrityError) as exc_info:
        async with session_factory() as session, session.begin():
            await FirmsRepository(session).apply_balance_deltas({firm.id: -101})

    _assert_pg_error(
        exc_info.value,
        "23514",
        "ck_firms_balance_cents_non_negative",
    )


@pytest.mark.parametrize("amount_cents", [0, -5])
async def test_amount_check_constraint(make_firm, session_factory, amount_cents) -> None:
    firm = await make_firm()
    record = NewPaymentRecord(
        payer_firm_id=firm.id,
        payee_firm_id=firm.id,
        amount_cents=amount_cents,
        description="invalid amount",
    )

    with pytest.raises(IntegrityError) as exc_info:
        async with session_factory() as session, session.begin():
            await PaymentsRepository(session).create_many([record])

    _assert_pg_error(
        exc_info.value,
        "23514",
        "ck_payments_amount_cents_positive",
    )


async def test_unknown_payer_fk_constraint(make_firm, session_factory) -> None:
    payee = await make_firm()
    record = NewPaymentRecord(
        payer_firm_id=999_999,
        payee_firm_id=payee.id,
        amount_cents=100,
        description="unknown payer",
    )

    with pytest.raises(IntegrityError) as exc_info:
        async with session_factory() as session, session.begin():
            await PaymentsRepository(session).create_many([record])

    _assert_pg_error(
        exc_info.value,
        "23503",
        "fk_payments_payer_firm_id_firms",
    )


async def test_unknown_payee_fk_constraint(make_firm, session_factory) -> None:
    payer = await make_firm()
    record = NewPaymentRecord(
        payer_firm_id=payer.id,
        payee_firm_id=999_999,
        amount_cents=100,
        description="unknown payee",
    )

    with pytest.raises(IntegrityError) as exc_info:
        async with session_factory() as session, session.begin():
            await PaymentsRepository(session).create_many([record])

    _assert_pg_error(
        exc_info.value,
        "23503",
        "fk_payments_payee_firm_id_firms",
    )


async def test_deleting_referenced_firm_is_restricted(make_firm, session_factory) -> None:
    payer = await make_firm()
    payee = await make_firm()

    async with session_factory() as session, session.begin():
        await PaymentsRepository(session).create_many(
            [
                NewPaymentRecord(
                    payer_firm_id=payer.id,
                    payee_firm_id=payee.id,
                    amount_cents=100,
                    description="referenced",
                )
            ]
        )

    for firm, constraint in (
        (payer, "fk_payments_payer_firm_id_firms"),
        (payee, "fk_payments_payee_firm_id_firms"),
    ):
        with pytest.raises(IntegrityError) as exc_info:
            async with session_factory() as session, session.begin():
                await session.execute(delete(Firm).where(Firm.id == firm.id))

        _assert_pg_error(exc_info.value, "23503", constraint)
