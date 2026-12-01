from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.services.bulk_payment import BulkPaymentService


async def get_session(request: Request) -> AsyncIterator[AsyncSession]:
    session_factory = request.app.state.session_factory
    if session_factory is None:
        raise RuntimeError("Database session factory is not initialized")

    async with session_factory() as session:
        yield session


def get_bulk_payment_service(
    session: Annotated[AsyncSession, Depends(get_session)],
) -> BulkPaymentService:
    return BulkPaymentService(session)
