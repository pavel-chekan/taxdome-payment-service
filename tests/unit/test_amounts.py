from __future__ import annotations

import ast
import re
from decimal import Decimal, localcontext
from pathlib import Path

import pytest

from app.amounts import (
    BIGINT_MAX,
    ERR_AMOUNT_EMPTY,
    ERR_AMOUNT_FORMAT,
    ERR_AMOUNT_NOT_POSITIVE,
    ERR_AMOUNT_OVERFLOW,
    ERR_AMOUNT_TOO_LONG,
    ERR_AMOUNT_TYPE,
    ERR_TOTAL_CENTS_TYPE,
    ERR_TOTAL_EMPTY,
    ERR_TOTAL_OVERFLOW,
    MAX_AMOUNT_CENTS,
    MAX_AMOUNT_STR_LENGTH,
    parse_amount_to_cents,
    validate_total_amount_cents,
)

PROJECT_ROOT = Path(__file__).resolve().parents[2]
PHASE_3_SOURCES = (
    PROJECT_ROOT / "app" / "amounts.py",
    PROJECT_ROOT / "app" / "api" / "schemas" / "payments.py",
)


@pytest.mark.parametrize(
    ("amount", "expected_cents"),
    [
        ("300", 30000),
        ("300.5", 30050),
        ("300.50", 30050),
        ("0.01", 1),
        ("100", 10000),
        ("100.5", 10050),
        ("100.55", 10055),
        ("1200.75", 120075),
        ("92233720368547758.07", BIGINT_MAX),
    ],
)
def test_parse_amount_accepts_valid_strings(amount: str, expected_cents: int) -> None:
    result = parse_amount_to_cents(amount)

    assert result == expected_cents
    assert type(result) is int


@pytest.mark.parametrize(
    ("amount", "message"),
    [
        ("", ERR_AMOUNT_EMPTY),
        ("0", ERR_AMOUNT_NOT_POSITIVE),
        ("0.0", ERR_AMOUNT_NOT_POSITIVE),
        ("0.00", ERR_AMOUNT_NOT_POSITIVE),
        ("-10", ERR_AMOUNT_FORMAT),
        ("+10", ERR_AMOUNT_FORMAT),
        ("1e3", ERR_AMOUNT_FORMAT),
        ("10.999", ERR_AMOUNT_FORMAT),
        ("1.000", ERR_AMOUNT_FORMAT),
        ("abc", ERR_AMOUNT_FORMAT),
        ("$100", ERR_AMOUNT_FORMAT),
        (".50", ERR_AMOUNT_FORMAT),
        ("10.", ERR_AMOUNT_FORMAT),
        (" 100", ERR_AMOUNT_FORMAT),
        ("100 ", ERR_AMOUNT_FORMAT),
        ("100\n", ERR_AMOUNT_FORMAT),
        ("1,000", ERR_AMOUNT_FORMAT),
        ("007.50", ERR_AMOUNT_FORMAT),
        ("00.50", ERR_AMOUNT_FORMAT),
        ("00", ERR_AMOUNT_FORMAT),
        ("\u0663\u0660\u0660", ERR_AMOUNT_FORMAT),
        ("\uff11\uff10\uff10", ERR_AMOUNT_FORMAT),
        ("92233720368547758.08", ERR_AMOUNT_OVERFLOW),
        ("9" * MAX_AMOUNT_STR_LENGTH, ERR_AMOUNT_OVERFLOW),
        ("9" * (MAX_AMOUNT_STR_LENGTH + 1), ERR_AMOUNT_TOO_LONG),
        ("0" * 1000, ERR_AMOUNT_TOO_LONG),
    ],
)
def test_parse_amount_rejects_invalid_strings(amount: str, message: str) -> None:
    with pytest.raises(ValueError, match=re.escape(message)):
        parse_amount_to_cents(amount)


@pytest.mark.parametrize(
    "amount",
    [123, 1.5, Decimal("1.00"), True, None, b"300", [300], {"amount": "300"}],
)
def test_parse_amount_rejects_non_strings(amount: object) -> None:
    with pytest.raises(ValueError, match=re.escape(ERR_AMOUNT_TYPE)):
        parse_amount_to_cents(amount)  # type: ignore[arg-type]


def test_parse_amount_isolated_from_ambient_decimal_context() -> None:
    with localcontext() as ambient:
        ambient.prec = 4

        assert parse_amount_to_cents("1200.75") == 120075
        assert parse_amount_to_cents("92233720368547758.07") == BIGINT_MAX
        assert ambient.prec == 4


@pytest.mark.parametrize(
    ("amounts_cents", "expected_total"),
    [
        ([1], 1),
        ([1, 2, 3], 6),
        ([100, 250], 350),
        ([BIGINT_MAX], BIGINT_MAX),
        ((5, 10, 15), 30),
    ],
)
def test_validate_total_accepts_valid_cents(
    amounts_cents: list[int] | tuple[int, ...], expected_total: int
) -> None:
    result = validate_total_amount_cents(amounts_cents)

    assert result == expected_total
    assert type(result) is int


def test_validate_total_accepts_generator() -> None:
    result = validate_total_amount_cents(cents for cents in (100, 250))

    assert result == 350


@pytest.mark.parametrize(
    ("amounts_cents", "message"),
    [
        ([], ERR_TOTAL_EMPTY),
        ([0], ERR_AMOUNT_NOT_POSITIVE),
        ([-1], ERR_AMOUNT_NOT_POSITIVE),
        ([1.0], ERR_TOTAL_CENTS_TYPE),
        ([True], ERR_TOTAL_CENTS_TYPE),
        (["1"], ERR_TOTAL_CENTS_TYPE),
        ([Decimal("1")], ERR_TOTAL_CENTS_TYPE),
        ([MAX_AMOUNT_CENTS + 1], ERR_AMOUNT_OVERFLOW),
        ([BIGINT_MAX, 1], ERR_TOTAL_OVERFLOW),
        ([BIGINT_MAX, BIGINT_MAX], ERR_TOTAL_OVERFLOW),
    ],
)
def test_validate_total_rejects_invalid_cents(amounts_cents: list[object], message: str) -> None:
    with pytest.raises(ValueError, match=re.escape(message)):
        validate_total_amount_cents(amounts_cents)  # type: ignore[arg-type]


def test_validate_total_rejects_empty_iterator() -> None:
    with pytest.raises(ValueError, match=re.escape(ERR_TOTAL_EMPTY)):
        validate_total_amount_cents(iter(()))


def _find_float_usage(tree: ast.AST, filename: str) -> list[str]:
    """Statically flag float-related constructs.

    This is a guard, not a proof: it catches the obvious ways a float can
    enter money code but cannot reason about dynamic behavior.
    """
    offenders: list[str] = []

    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, float):
            offenders.append(f"{filename}:{node.lineno} float literal")
        if isinstance(node, ast.Name) and node.id == "float":
            offenders.append(f"{filename}:{node.lineno} float name")
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
            offenders.append(f"{filename}:{node.lineno} true division")
        if isinstance(node, ast.Attribute) and node.attr == "float":
            offenders.append(f"{filename}:{node.lineno} float attribute")

    return offenders


@pytest.mark.parametrize("path", PHASE_3_SOURCES, ids=lambda path: path.name)
def test_phase_3_sources_contain_no_float(path: Path) -> None:
    """Static guard (not a proof) against floats in Phase 3 money code."""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))

    offenders = _find_float_usage(tree, str(path))

    assert not offenders, offenders


def test_float_guard_detects_true_division() -> None:
    tree = ast.parse("x = 1 / 2", filename="<snippet>")

    assert _find_float_usage(tree, "<snippet>")
