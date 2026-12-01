from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from sqlalchemy import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.payment import Payment


@dataclass(frozen=True, slots=True)
class NewPaymentRecord:
    payer_firm_id: int
    payee_firm_id: int
    amount_cents: int
    description: str


class PaymentsRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def create_many(self, records: Sequence[NewPaymentRecord]) -> list[int]:
        """Insert payment rows and return their IDs in input order."""
        if not records:
            return []

        statement = insert(Payment).returning(
            Payment.id,
            sort_by_parameter_order=True,
        )
        parameters = [
            {
                "payer_firm_id": record.payer_firm_id,
                "payee_firm_id": record.payee_firm_id,
                "amount_cents": record.amount_cents,
                "description": record.description,
            }
            for record in records
        ]

        result = await self._session.scalars(statement, parameters)
        return list(result.all())
