from __future__ import annotations

from typing import Literal
from uuid import UUID

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictInt,
    StrictStr,
    field_validator,
    model_validator,
)

from app.amounts import (
    MAX_TOTAL_AMOUNT_CENTS,
    parse_amount_to_cents,
    validate_total_amount_cents,
)

MAX_PAYMENTS_PER_REQUEST = 500
MAX_DESCRIPTION_LENGTH = 500

ERR_DESCRIPTION_INVALID = "Description contains characters that cannot be stored"


class PaymentItemRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=False)

    amount: StrictStr
    payee_firm_uuid: UUID
    description: StrictStr = Field(default="", max_length=MAX_DESCRIPTION_LENGTH)

    @field_validator("amount")
    @classmethod
    def _validate_amount(cls, value: str) -> str:
        parse_amount_to_cents(value)
        return value

    @field_validator("description")
    @classmethod
    def _validate_description(cls, value: str) -> str:
        if "\x00" in value:
            raise ValueError(ERR_DESCRIPTION_INVALID)
        try:
            value.encode("utf-8")
        except UnicodeEncodeError:
            raise ValueError(ERR_DESCRIPTION_INVALID) from None
        return value

    @property
    def amount_cents(self) -> int:
        return parse_amount_to_cents(self.amount)


class BulkPaymentRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=False)

    payer_firm_uuid: UUID
    payments: list[PaymentItemRequest] = Field(
        min_length=1,
        max_length=MAX_PAYMENTS_PER_REQUEST,
    )

    @model_validator(mode="after")
    def _validate_total(self) -> BulkPaymentRequest:
        validate_total_amount_cents(item.amount_cents for item in self.payments)
        return self

    @property
    def total_amount_cents(self) -> int:
        return validate_total_amount_cents(item.amount_cents for item in self.payments)


class BulkPaymentResponse(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, from_attributes=True)

    status: Literal["created"] = "created"
    total_amount_cents: StrictInt = Field(gt=0, le=MAX_TOTAL_AMOUNT_CENTS)
    payments_created: StrictInt = Field(gt=0, le=MAX_PAYMENTS_PER_REQUEST)
