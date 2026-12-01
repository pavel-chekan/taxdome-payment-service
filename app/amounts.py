from __future__ import annotations

import re
from collections.abc import Iterable
from decimal import Decimal, Inexact, InvalidOperation, Rounded, localcontext

BIGINT_MAX = (1 << 63) - 1
MAX_AMOUNT_CENTS = BIGINT_MAX
MAX_TOTAL_AMOUNT_CENTS = BIGINT_MAX
MAX_AMOUNT_STR_LENGTH = 64

_AMOUNT_PATTERN = re.compile(r"(?:0|[1-9][0-9]*)(?:\.[0-9]{1,2})?")
_CENT_QUANTUM = Decimal("0.01")
_DECIMAL_PRECISION = 70

ERR_AMOUNT_TYPE = "Amount must be a string"
ERR_AMOUNT_EMPTY = "Amount must not be empty"
ERR_AMOUNT_TOO_LONG = "Amount exceeds maximum allowed length"
ERR_AMOUNT_FORMAT = (
    "Invalid amount format: must be a positive decimal string with at most two decimal places"
)
ERR_AMOUNT_NOT_POSITIVE = "Amount must be greater than zero"
ERR_AMOUNT_OVERFLOW = "Amount exceeds maximum allowed value"
ERR_TOTAL_EMPTY = "At least one payment amount is required"
ERR_TOTAL_CENTS_TYPE = "Amount in cents must be an integer"
ERR_TOTAL_OVERFLOW = "Total payment amount exceeds maximum allowed value"


def parse_amount_to_cents(amount: str) -> int:
    """Parse a positive USD amount string into integer cents.

    Raises ``ValueError`` with one of the ``ERR_AMOUNT_*`` messages when the
    amount is not a string, empty, too long, malformed, zero, or too large.
    """
    if not isinstance(amount, str):
        raise ValueError(ERR_AMOUNT_TYPE)
    if not amount:
        raise ValueError(ERR_AMOUNT_EMPTY)
    if len(amount) > MAX_AMOUNT_STR_LENGTH:
        raise ValueError(ERR_AMOUNT_TOO_LONG)
    if _AMOUNT_PATTERN.fullmatch(amount) is None:
        raise ValueError(ERR_AMOUNT_FORMAT)

    with localcontext() as ctx:
        ctx.prec = _DECIMAL_PRECISION
        ctx.traps[InvalidOperation] = True
        ctx.traps[Inexact] = True
        ctx.traps[Rounded] = True

        value = Decimal(amount)
        if not value.is_finite():
            raise ValueError(ERR_AMOUNT_FORMAT)

        quantized = value.quantize(_CENT_QUANTUM)
        cents = int(quantized * 100)

    if cents <= 0:
        raise ValueError(ERR_AMOUNT_NOT_POSITIVE)
    if cents > MAX_AMOUNT_CENTS:
        raise ValueError(ERR_AMOUNT_OVERFLOW)

    return cents


def validate_total_amount_cents(amounts_cents: Iterable[int]) -> int:
    """Sum integer cents, rejecting invalid items and total overflow."""
    total = 0
    seen_any = False

    for amount_cents in amounts_cents:
        if isinstance(amount_cents, bool) or not isinstance(amount_cents, int):
            raise ValueError(ERR_TOTAL_CENTS_TYPE)
        if amount_cents <= 0:
            raise ValueError(ERR_AMOUNT_NOT_POSITIVE)
        if amount_cents > MAX_AMOUNT_CENTS:
            raise ValueError(ERR_AMOUNT_OVERFLOW)

        total += amount_cents
        if total > MAX_TOTAL_AMOUNT_CENTS:
            raise ValueError(ERR_TOTAL_OVERFLOW)

        seen_any = True

    if not seen_any:
        raise ValueError(ERR_TOTAL_EMPTY)

    return total
