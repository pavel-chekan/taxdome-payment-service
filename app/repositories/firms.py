from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.firm import Firm


@dataclass(frozen=True, slots=True)
class MissingFirms:
    payer_missing: bool
    missing_payee_uuids: tuple[UUID, ...]

    @property
    def has_missing(self) -> bool:
        return self.payer_missing or bool(self.missing_payee_uuids)


def find_missing_firm_uuids(
    *,
    found_by_uuid: Mapping[UUID, Firm],
    payer_uuid: UUID,
    payee_uuids: Iterable[UUID],
) -> MissingFirms:
    """Identify payer/payee UUIDs absent from an already-locked firm mapping."""
    missing_payee_uuids: list[UUID] = []
    seen: set[UUID] = set()

    for payee_uuid in payee_uuids:
        if payee_uuid in found_by_uuid or payee_uuid in seen:
            continue
        seen.add(payee_uuid)
        missing_payee_uuids.append(payee_uuid)

    return MissingFirms(
        payer_missing=payer_uuid not in found_by_uuid,
        missing_payee_uuids=tuple(missing_payee_uuids),
    )


class FirmsRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def lock_by_uuids(self, firm_uuids: Collection[UUID]) -> dict[UUID, Firm]:
        """Lock all matching firms in ascending ID order and return them by UUID.

        Assumes PostgreSQL READ COMMITTED. The generated statement is a
        LockRows node over a Sort on ``firms.id`` for a single-table query, so
        locks are acquired in ascending ID order. Every balance-mutating code
        path must follow the same locking protocol or the invariant is not
        guaranteed. Deterministic ordering reduces, but cannot eliminate,
        residual deadlock risk in future extensions.
        """
        uuids = sorted(set(firm_uuids))
        if not uuids:
            return {}

        statement = (
            select(Firm)
            .where(Firm.uuid.in_(uuids))
            .order_by(Firm.id.asc())
            .with_for_update()
            .execution_options(populate_existing=True)
        )

        firms = (await self._session.scalars(statement)).all()
        return {firm.uuid: firm for firm in firms}

    async def apply_balance_deltas(self, deltas_by_firm_id: Mapping[int, int]) -> None:
        """Apply integer cent deltas to firm balances without committing.

        Updates are applied one firm at a time in ascending firm ID order. If
        any update raises (missing firm ID, CHECK violation), earlier updates
        in the loop may already have been applied within the current
        transaction, so the caller must roll back the transaction.
        """
        if not deltas_by_firm_id:
            return

        for firm_id, delta in deltas_by_firm_id.items():
            if isinstance(firm_id, bool) or not isinstance(firm_id, int):
                raise TypeError("Firm id must be an integer")
            if isinstance(delta, bool) or not isinstance(delta, int):
                raise TypeError("Balance delta must be an integer")

        for firm_id in sorted(deltas_by_firm_id):
            delta = deltas_by_firm_id[firm_id]
            if delta == 0:
                continue

            statement = (
                update(Firm)
                .where(Firm.id == firm_id)
                .values(balance_cents=Firm.balance_cents + delta)
                .returning(Firm)
                .execution_options(synchronize_session=False, populate_existing=True)
            )
            firm = await self._session.scalar(statement)
            if firm is None:
                raise LookupError(f"Firm with id={firm_id} not found")
