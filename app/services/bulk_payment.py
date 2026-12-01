from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession

from app.amounts import validate_total_amount_cents
from app.api.schemas.payments import BulkPaymentRequest
from app.exceptions import (
    InsufficientFundsError,
    PayeeNotFoundError,
    PayerNotFoundError,
)
from app.repositories.firms import FirmsRepository, find_missing_firm_uuids
from app.repositories.payments import NewPaymentRecord, PaymentsRepository


@dataclass(frozen=True, slots=True)
class BulkPaymentResult:
    total_amount_cents: int
    payments_created: int


def compute_balance_deltas(
    *,
    payer_firm_id: int,
    payee_amounts: Sequence[tuple[int, int]],
) -> dict[int, int]:
    """Compute net balance deltas for a payer and its payees."""
    if isinstance(payer_firm_id, bool) or not isinstance(payer_firm_id, int):
        raise TypeError("Firm id must be an integer")

    for payee_firm_id, _ in payee_amounts:
        if isinstance(payee_firm_id, bool) or not isinstance(payee_firm_id, int):
            raise TypeError("Firm id must be an integer")

    total = validate_total_amount_cents(amount_cents for _, amount_cents in payee_amounts)
    deltas = {payer_firm_id: -total}

    for payee_firm_id, amount_cents in payee_amounts:
        deltas[payee_firm_id] = deltas.get(payee_firm_id, 0) + amount_cents

    return {firm_id: delta for firm_id, delta in deltas.items() if delta != 0}


class BulkPaymentService:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session
        self._firms = FirmsRepository(session)
        self._payments = PaymentsRepository(session)

    async def execute(self, request: BulkPaymentRequest) -> BulkPaymentResult:
        normalized = [
            (item.payee_firm_uuid, item.amount_cents, item.description) for item in request.payments
        ]
        total = validate_total_amount_cents(amount_cents for _, amount_cents, _ in normalized)
        requested = {
            request.payer_firm_uuid,
            *(payee_uuid for payee_uuid, _, _ in normalized),
        }

        async with self._session.begin():
            locked = await self._firms.lock_by_uuids(requested)

            missing = find_missing_firm_uuids(
                found_by_uuid=locked,
                payer_uuid=request.payer_firm_uuid,
                payee_uuids=(payee_uuid for payee_uuid, _, _ in normalized),
            )
            if missing.payer_missing:
                raise PayerNotFoundError(request.payer_firm_uuid)
            if missing.missing_payee_uuids:
                raise PayeeNotFoundError(missing.missing_payee_uuids)

            payer = locked[request.payer_firm_uuid]
            records = [
                NewPaymentRecord(
                    payer_firm_id=payer.id,
                    payee_firm_id=locked[payee_uuid].id,
                    amount_cents=amount_cents,
                    description=description,
                )
                for payee_uuid, amount_cents, description in normalized
            ]
            deltas = compute_balance_deltas(
                payer_firm_id=payer.id,
                payee_amounts=[(record.payee_firm_id, record.amount_cents) for record in records],
            )

            if payer.balance_cents < total:
                raise InsufficientFundsError(
                    payer_firm_uuid=payer.uuid,
                    required_cents=total,
                    available_cents=payer.balance_cents,
                )

            await self._firms.apply_balance_deltas(deltas)
            created_ids = await self._payments.create_many(records)

        return BulkPaymentResult(
            total_amount_cents=total,
            payments_created=len(created_ids),
        )
