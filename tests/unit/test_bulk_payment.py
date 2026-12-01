from __future__ import annotations

import ast
import os
import re
import subprocess
import sys
from pathlib import Path
from uuid import uuid4

import pytest

from app.amounts import (
    BIGINT_MAX,
    ERR_AMOUNT_NOT_POSITIVE,
    ERR_AMOUNT_OVERFLOW,
    ERR_TOTAL_CENTS_TYPE,
    ERR_TOTAL_EMPTY,
    ERR_TOTAL_OVERFLOW,
)
from app.api.schemas.payments import BulkPaymentResponse
from app.exceptions import (
    DomainError,
    InsufficientFundsError,
    PayeeNotFoundError,
    PayerNotFoundError,
)
from app.services import (
    BulkPaymentResult,
    compute_balance_deltas,
)

PROJECT_ROOT = Path(__file__).resolve().parents[2]
PHASE_5_SOURCES = (
    PROJECT_ROOT / "app" / "exceptions.py",
    PROJECT_ROOT / "app" / "services" / "__init__.py",
    PROJECT_ROOT / "app" / "services" / "bulk_payment.py",
)
FORBIDDEN_IMPORT_ROOTS = {"fastapi", "starlette", "httpx", "http"}


def test_compute_balance_deltas_single_payee() -> None:
    deltas = compute_balance_deltas(payer_firm_id=1, payee_amounts=[(2, 100)])

    assert deltas == {1: -100, 2: 100}
    assert sum(deltas.values()) == 0


def test_compute_balance_deltas_multiple_payees() -> None:
    deltas = compute_balance_deltas(payer_firm_id=1, payee_amounts=[(2, 100), (3, 250)])

    assert deltas == {1: -350, 2: 100, 3: 250}
    assert sum(deltas.values()) == 0


def test_compute_balance_deltas_aggregates_duplicate_payees() -> None:
    deltas = compute_balance_deltas(
        payer_firm_id=1,
        payee_amounts=[(2, 100), (2, 250), (3, 50), (2, 50)],
    )

    assert deltas == {1: -450, 2: 400, 3: 50}
    assert sum(deltas.values()) == 0


@pytest.mark.parametrize(
    "payee_amounts",
    [
        [(1, 500)],
        [(1, 200), (1, 300)],
    ],
)
def test_compute_balance_deltas_pure_self_payment(payee_amounts: list[tuple[int, int]]) -> None:
    deltas = compute_balance_deltas(payer_firm_id=1, payee_amounts=payee_amounts)

    assert deltas == {}
    assert sum(deltas.values()) == 0


def test_compute_balance_deltas_mixed_self_and_others() -> None:
    deltas = compute_balance_deltas(
        payer_firm_id=1,
        payee_amounts=[(1, 500), (2, 300), (2, 100), (1, 200)],
    )

    assert deltas == {1: -400, 2: 400}
    assert sum(deltas.values()) == 0


def test_compute_balance_deltas_rejects_empty() -> None:
    with pytest.raises(ValueError, match=re.escape(ERR_TOTAL_EMPTY)):
        compute_balance_deltas(payer_firm_id=1, payee_amounts=[])


@pytest.mark.parametrize(
    ("payee_amounts", "message"),
    [
        ([(2, 0)], ERR_AMOUNT_NOT_POSITIVE),
        ([(2, -1)], ERR_AMOUNT_NOT_POSITIVE),
        ([(2, True)], ERR_TOTAL_CENTS_TYPE),
        ([(2, 1.5)], ERR_TOTAL_CENTS_TYPE),
        ([(2, BIGINT_MAX + 1)], ERR_AMOUNT_OVERFLOW),
        ([(2, BIGINT_MAX), (3, 1)], ERR_TOTAL_OVERFLOW),
    ],
)
def test_compute_balance_deltas_rejects_invalid_amounts(
    payee_amounts: list[tuple[int, int]], message: str
) -> None:
    with pytest.raises(ValueError, match=re.escape(message)):
        compute_balance_deltas(payer_firm_id=1, payee_amounts=payee_amounts)


@pytest.mark.parametrize(
    ("payer_firm_id", "payee_amounts"),
    [
        (True, [(2, 100)]),
        ("1", [(2, 100)]),
        (1, [(True, 100)]),
        (1, [("2", 100)]),
    ],
)
def test_compute_balance_deltas_rejects_invalid_firm_ids(
    payer_firm_id: object, payee_amounts: list[tuple[object, int]]
) -> None:
    with pytest.raises(TypeError, match="Firm id must be an integer"):
        compute_balance_deltas(  # type: ignore[arg-type]
            payer_firm_id=payer_firm_id,
            payee_amounts=payee_amounts,
        )


def test_domain_errors_share_base_and_have_no_status_code() -> None:
    errors = [
        PayerNotFoundError(uuid4()),
        PayeeNotFoundError((uuid4(),)),
        InsufficientFundsError(
            payer_firm_uuid=uuid4(),
            required_cents=1,
            available_cents=0,
        ),
    ]

    for error in errors:
        assert isinstance(error, DomainError)
        assert not hasattr(error, "status_code")


def test_payer_not_found_error() -> None:
    payer_firm_uuid = uuid4()

    error = PayerNotFoundError(payer_firm_uuid)

    assert error.payer_firm_uuid == payer_firm_uuid
    assert str(error) == f"Payer firm not found: {payer_firm_uuid}"


def test_payee_not_found_error_normalizes_uuids_and_rejects_empty() -> None:
    first = uuid4()
    second = uuid4()

    error = PayeeNotFoundError([first, second, first])

    assert error.missing_payee_uuids == (first, second, first)
    assert isinstance(error.missing_payee_uuids, tuple)
    assert str(first) in str(error)
    assert str(second) in str(error)

    with pytest.raises(ValueError, match="missing_payee_uuids must not be empty"):
        PayeeNotFoundError([])


def test_insufficient_funds_error() -> None:
    payer_firm_uuid = uuid4()

    error = InsufficientFundsError(
        payer_firm_uuid=payer_firm_uuid,
        required_cents=150_075,
        available_cents=100_000,
    )

    assert error.payer_firm_uuid == payer_firm_uuid
    assert error.required_cents == 150_075
    assert error.available_cents == 100_000
    assert str(error) == (
        f"Insufficient balance for payer {payer_firm_uuid}: "
        "required 150075 cents, available 100000 cents"
    )


def test_bulk_payment_result_maps_to_response() -> None:
    result = BulkPaymentResult(total_amount_cents=150_075, payments_created=2)

    response = BulkPaymentResponse.model_validate(result)

    assert response.status == "created"
    assert response.total_amount_cents == 150_075
    assert response.payments_created == 2
    assert type(response.total_amount_cents) is int
    assert type(response.payments_created) is int


def test_phase_5_sources_are_float_and_http_free() -> None:
    for path in PHASE_5_SOURCES:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))

        for node in ast.walk(tree):
            if isinstance(node, ast.Constant):
                assert not isinstance(node.value, float), f"{path}: float literal"
            if isinstance(node, ast.Name):
                assert node.id != "float", f"{path}: float name"
            if isinstance(node, ast.BinOp):
                assert not isinstance(node.op, ast.Div), f"{path}: true division"

        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                roots = {alias.name.split(".")[0] for alias in node.names}
            elif isinstance(node, ast.ImportFrom) and node.module is not None:
                roots = {node.module.split(".")[0]}
            else:
                continue
            assert not roots & FORBIDDEN_IMPORT_ROOTS, f"{path}: HTTP import {roots}"


def test_services_import_without_database_url() -> None:
    env = os.environ.copy()
    env.pop("DATABASE_URL", None)
    env["PYTHONPATH"] = str(PROJECT_ROOT)

    code = (
        "import sys\n"
        "import app.exceptions\n"
        "import app.services\n"
        "from app.services import BulkPaymentService\n"
        "assert 'app.db.session' not in sys.modules\n"
        "assert 'app.main' not in sys.modules\n"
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
