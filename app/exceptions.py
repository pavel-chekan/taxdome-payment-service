from __future__ import annotations

from collections.abc import Sequence
from uuid import UUID

__all__ = [
    "DomainError",
    "InsufficientFundsError",
    "PayeeNotFoundError",
    "PayerNotFoundError",
]


class DomainError(Exception):
    """Base class for business-rule failures."""


class PayerNotFoundError(DomainError):
    def __init__(self, payer_firm_uuid: UUID) -> None:
        self.payer_firm_uuid = payer_firm_uuid
        super().__init__(f"Payer firm not found: {payer_firm_uuid}")


class PayeeNotFoundError(DomainError):
    def __init__(self, missing_payee_uuids: Sequence[UUID]) -> None:
        normalized = tuple(missing_payee_uuids)
        if not normalized:
            raise ValueError("missing_payee_uuids must not be empty")

        self.missing_payee_uuids = normalized
        listed = ", ".join(str(payee_uuid) for payee_uuid in normalized)
        super().__init__(f"Payee firms not found: {listed}")


class InsufficientFundsError(DomainError):
    def __init__(
        self,
        *,
        payer_firm_uuid: UUID,
        required_cents: int,
        available_cents: int,
    ) -> None:
        self.payer_firm_uuid = payer_firm_uuid
        self.required_cents = required_cents
        self.available_cents = available_cents
        super().__init__(
            f"Insufficient balance for payer {payer_firm_uuid}: "
            f"required {required_cents} cents, available {available_cents} cents"
        )
