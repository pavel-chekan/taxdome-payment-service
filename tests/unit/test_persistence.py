from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import BigInteger, CheckConstraint, ForeignKeyConstraint, Text, Uuid
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.db.base import Base
from app.db.session import (
    ASYNC_POSTGRES_SCHEME,
    create_engine,
    create_session_factory,
    validate_database_url,
)
from app.models import Firm, Payment

PROJECT_ROOT = Path(__file__).resolve().parents[2]
TEST_DATABASE_URL = "postgresql+asyncpg://postgres:postgres@localhost:1/firm_payments"


def _table(name: str) -> Any:
    return Base.metadata.tables[name]


def _constraints(table_name: str) -> dict[str, Any]:
    return {constraint.name: constraint for constraint in _table(table_name).constraints}


def _check_constraints(table_name: str) -> dict[str, CheckConstraint]:
    return {
        constraint.name: constraint
        for constraint in _table(table_name).constraints
        if isinstance(constraint, CheckConstraint)
    }


def _index_names(table_name: str) -> set[str]:
    return {index.name for index in _table(table_name).indexes}


def test_metadata_contains_only_expected_tables() -> None:
    assert Firm.__tablename__ == "firms"
    assert Payment.__tablename__ == "payments"
    assert set(Base.metadata.tables) == {"firms", "payments"}


@pytest.mark.parametrize(
    ("table_name", "column_name", "column_type", "nullable"),
    [
        ("firms", "id", BigInteger, False),
        ("firms", "name", Text, False),
        ("firms", "balance_cents", BigInteger, False),
        ("firms", "uuid", Uuid, False),
        ("payments", "id", BigInteger, False),
        ("payments", "payer_firm_id", BigInteger, False),
        ("payments", "payee_firm_id", BigInteger, False),
        ("payments", "amount_cents", BigInteger, False),
        ("payments", "description", Text, False),
    ],
)
def test_column_types_nullability_and_server_defaults(
    table_name: str, column_name: str, column_type: type, nullable: bool
) -> None:
    column = _table(table_name).c[column_name]

    assert isinstance(column.type, column_type)
    assert column.nullable is nullable
    assert column.server_default is None


def test_primary_keys_are_bigint_ids() -> None:
    for table_name in ("firms", "payments"):
        constraints = _constraints(table_name)

        assert f"pk_{table_name}" in constraints
        primary_key = constraints[f"pk_{table_name}"]
        assert list(primary_key.columns.keys()) == ["id"]
        assert isinstance(primary_key.columns["id"].type, BigInteger)


def test_uuid_unique_constraint_exists_without_redundant_index() -> None:
    constraints = _constraints("firms")

    assert "uq_firms_uuid" in constraints
    unique = constraints["uq_firms_uuid"]
    assert list(unique.columns.keys()) == ["uuid"]
    assert "ix_firms_uuid" not in _index_names("firms")
    assert _index_names("firms") == set()


def test_check_constraint_names_and_expressions() -> None:
    firms_checks = _check_constraints("firms")
    payments_checks = _check_constraints("payments")

    assert set(firms_checks) == {"ck_firms_balance_cents_non_negative"}
    assert "".join(str(firms_checks["ck_firms_balance_cents_non_negative"].sqltext).split()) == (
        "balance_cents>=0"
    )
    assert set(payments_checks) == {"ck_payments_amount_cents_positive"}
    assert "".join(str(payments_checks["ck_payments_amount_cents_positive"].sqltext).split()) == (
        "amount_cents>0"
    )


@pytest.mark.parametrize(
    ("column_name", "constraint_name"),
    [
        ("payer_firm_id", "fk_payments_payer_firm_id_firms"),
        ("payee_firm_id", "fk_payments_payee_firm_id_firms"),
    ],
)
def test_foreign_keys_restrict_deletes(column_name: str, constraint_name: str) -> None:
    constraints = _constraints("payments")

    assert constraint_name in constraints
    foreign_key = constraints[constraint_name]
    assert isinstance(foreign_key, ForeignKeyConstraint)
    assert list(foreign_key.columns.keys()) == [column_name]
    assert foreign_key.referred_table.name == "firms"
    assert list(foreign_key.referred_table.primary_key.columns.keys()) == ["id"]
    assert foreign_key.ondelete == "RESTRICT"


def test_payment_firm_id_indexes_exist() -> None:
    assert _index_names("payments") == {
        "ix_payments_payer_firm_id",
        "ix_payments_payee_firm_id",
    }


@pytest.mark.parametrize("url", ["", " ", "\t\n"])
def test_validate_database_url_rejects_blank(url: str) -> None:
    with pytest.raises(ValueError):
        validate_database_url(url)


def test_validate_database_url_rejects_non_async_scheme() -> None:
    with pytest.raises(ValueError):
        validate_database_url("postgresql://postgres:postgres@localhost:5432/firm_payments")


def test_validate_database_url_strips_whitespace() -> None:
    assert validate_database_url(f"  {TEST_DATABASE_URL}  ") == TEST_DATABASE_URL
    assert ASYNC_POSTGRES_SCHEME == "postgresql+asyncpg://"


async def test_create_engine_does_not_connect_and_enables_pre_ping() -> None:
    engine = create_engine(TEST_DATABASE_URL)

    try:
        assert isinstance(engine, AsyncEngine)
        assert engine.url.render_as_string(hide_password=False) == TEST_DATABASE_URL
        assert engine.sync_engine.pool._pre_ping is True
    finally:
        await engine.dispose()


async def test_session_factory_configures_expire_on_commit_and_autoflush() -> None:
    engine = create_engine(TEST_DATABASE_URL)

    try:
        factory = create_session_factory(engine)

        assert isinstance(factory, async_sessionmaker)
        async with factory() as session:
            assert isinstance(session, AsyncSession)
            assert session.sync_session.expire_on_commit is False
            assert session.autoflush is False
    finally:
        await engine.dispose()


def test_imports_have_no_side_effects_without_database_url() -> None:
    env = os.environ.copy()
    env.pop("DATABASE_URL", None)
    env["PYTHONPATH"] = str(PROJECT_ROOT)

    code = (
        "from app.models import Base, Firm, Payment\n"
        "import app.db.session as session\n"
        "assert set(Base.metadata.tables) == {'firms', 'payments'}\n"
        "assert set(Base.metadata.tables['firms'].columns.keys()) == "
        "{'id', 'name', 'balance_cents', 'uuid'}\n"
        "assert set(Base.metadata.tables['payments'].columns.keys()) == "
        "{'id', 'payer_firm_id', 'payee_firm_id', 'amount_cents', 'description'}\n"
        "assert not hasattr(session, 'engine')\n"
        "assert not hasattr(session, 'session_factory')\n"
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
