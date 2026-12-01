from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

PROJECT_ROOT = Path(__file__).resolve().parents[2]

EXPECTED_COLUMNS: dict[tuple[str, str], tuple[str, str]] = {
    ("firms", "id"): ("bigint", "int8"),
    ("firms", "name"): ("text", "text"),
    ("firms", "balance_cents"): ("bigint", "int8"),
    ("firms", "uuid"): ("uuid", "uuid"),
    ("payments", "id"): ("bigint", "int8"),
    ("payments", "payer_firm_id"): ("bigint", "int8"),
    ("payments", "payee_firm_id"): ("bigint", "int8"),
    ("payments", "amount_cents"): ("bigint", "int8"),
    ("payments", "description"): ("text", "text"),
}


def test_alembic_check_reports_no_drift(migrated_test_database_url: str) -> None:
    result = subprocess.run(
        [sys.executable, "-m", "alembic", "check"],
        cwd=PROJECT_ROOT,
        env={**os.environ, "DATABASE_URL": migrated_test_database_url},
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )

    assert result.returncode == 0, f"STDOUT:\n{result.stdout}\nSTDERR:\n{result.stderr}"


async def test_information_schema_columns(db_engine: AsyncEngine) -> None:
    query = text(
        """
        SELECT table_name, column_name, data_type, udt_name, is_nullable, column_default
        FROM information_schema.columns
        WHERE table_schema = 'public'
          AND table_name IN ('firms', 'payments')
        """
    )
    async with db_engine.connect() as connection:
        rows = (await connection.execute(query)).mappings().all()

    columns = {(row["table_name"], row["column_name"]): row for row in rows}

    assert set(columns) == set(EXPECTED_COLUMNS)
    for key, (data_type, udt_name) in EXPECTED_COLUMNS.items():
        row = columns[key]
        assert row["data_type"] == data_type
        assert row["udt_name"] == udt_name
        assert row["is_nullable"] == "NO"

    for key, row in columns.items():
        if key in {("firms", "id"), ("payments", "id")}:
            assert str(row["column_default"]).startswith("nextval(")
        else:
            assert row["column_default"] is None


async def test_check_constraints(db_engine: AsyncEngine) -> None:
    query = text(
        """
        SELECT c.conname, pg_get_constraintdef(c.oid) AS definition
        FROM pg_constraint AS c
        WHERE c.conrelid IN ('firms'::regclass, 'payments'::regclass)
          AND c.contype = 'c'
        """
    )
    async with db_engine.connect() as connection:
        rows = (await connection.execute(query)).mappings().all()

    checks = {row["conname"]: row["definition"] for row in rows}

    assert set(checks) == {
        "ck_firms_balance_cents_non_negative",
        "ck_payments_amount_cents_positive",
    }
    assert "balance_cents >= 0" in checks["ck_firms_balance_cents_non_negative"]
    assert "amount_cents > 0" in checks["ck_payments_amount_cents_positive"]


async def test_key_and_foreign_key_constraints(db_engine: AsyncEngine) -> None:
    query = text(
        """
        SELECT c.conname, c.contype::text AS contype, c.confdeltype::text AS confdeltype,
               pg_get_constraintdef(c.oid) AS definition
        FROM pg_constraint AS c
        WHERE c.conrelid IN ('firms'::regclass, 'payments'::regclass)
          AND c.contype IN ('p', 'u', 'f')
        """
    )
    async with db_engine.connect() as connection:
        rows = (await connection.execute(query)).mappings().all()

    constraints = {row["conname"]: row for row in rows}

    assert set(constraints) == {
        "pk_firms",
        "pk_payments",
        "uq_firms_uuid",
        "fk_payments_payer_firm_id_firms",
        "fk_payments_payee_firm_id_firms",
    }
    assert constraints["pk_firms"]["contype"] == "p"
    assert constraints["pk_payments"]["contype"] == "p"
    assert constraints["uq_firms_uuid"]["contype"] == "u"

    for name in ("fk_payments_payer_firm_id_firms", "fk_payments_payee_firm_id_firms"):
        foreign_key = constraints[name]
        assert foreign_key["contype"] == "f"
        assert foreign_key["confdeltype"] == "r"
        assert "ON DELETE RESTRICT" in foreign_key["definition"]


async def test_indexes(db_engine: AsyncEngine) -> None:
    query = text(
        """
        SELECT tablename, indexname
        FROM pg_indexes
        WHERE schemaname = 'public'
          AND tablename IN ('firms', 'payments')
        """
    )
    async with db_engine.connect() as connection:
        rows = (await connection.execute(query)).mappings().all()

    indexes: dict[str, set[str]] = {"firms": set(), "payments": set()}
    for row in rows:
        indexes[row["tablename"]].add(row["indexname"])

    assert indexes["firms"] == {"pk_firms", "uq_firms_uuid"}
    assert indexes["payments"] == {
        "pk_payments",
        "ix_payments_payer_firm_id",
        "ix_payments_payee_firm_id",
    }
