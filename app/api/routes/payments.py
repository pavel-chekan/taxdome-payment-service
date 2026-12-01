from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends

from app.api.dependencies import get_bulk_payment_service
from app.api.schemas.payments import BulkPaymentRequest, BulkPaymentResponse
from app.services.bulk_payment import BulkPaymentService

router = APIRouter(prefix="/v1", tags=["firm-payments"])


@router.post(
    "/firm-payments",
    status_code=201,
    response_model=BulkPaymentResponse,
)
async def create_firm_payments(
    payload: BulkPaymentRequest,
    service: Annotated[BulkPaymentService, Depends(get_bulk_payment_service)],
) -> BulkPaymentResponse:
    result = await service.execute(payload)
    return BulkPaymentResponse.model_validate(result)
