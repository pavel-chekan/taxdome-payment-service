from __future__ import annotations

import json
import re
from types import SimpleNamespace
from uuid import UUID

import pytest
from pydantic import ValidationError

from app.amounts import ERR_AMOUNT_FORMAT, ERR_AMOUNT_NOT_POSITIVE, ERR_TOTAL_OVERFLOW
from app.api.schemas import (
    MAX_DESCRIPTION_LENGTH,
    MAX_PAYMENTS_PER_REQUEST,
    BulkPaymentRequest,
    BulkPaymentResponse,
    PaymentItemRequest,
)
from app.api.schemas.payments import ERR_DESCRIPTION_INVALID

PINECREST_UUID = UUID("3f1c9a2e-7b4d-4c1e-9a55-2d8e6f0b7c41")
LOPEZ_UUID = UUID("8b2e4c71-0d3a-4f6e-b1c9-5a7d2e9f4c10")
NAIR_UUID = UUID("e5f18b3c-2a9d-4c07-8e6b-1d4a7f9c3b25")

CHALLENGE_PAYLOAD: dict[str, object] = {
    "payer_firm_uuid": str(PINECREST_UUID),
    "payments": [
        {
            "amount": "6250",
            "payee_firm_uuid": str(NAIR_UUID),
            "description": "Overflow returns, August 2026",
        },
        {
            "amount": "5800.5",
            "payee_firm_uuid": str(NAIR_UUID),
            "description": "Amended returns, August 2026",
        },
        {
            "amount": "1200.75",
            "payee_firm_uuid": str(LOPEZ_UUID),
            "description": "Bookkeeping cleanup, 3 clients",
        },
    ],
}


def _payment(**overrides: object) -> dict[str, object]:
    payment: dict[str, object] = {
        "amount": "100.00",
        "payee_firm_uuid": str(LOPEZ_UUID),
    }
    payment.update(overrides)
    return payment


def _payload(**overrides: object) -> dict[str, object]:
    payload: dict[str, object] = {
        "payer_firm_uuid": str(PINECREST_UUID),
        "payments": [_payment()],
    }
    payload.update(overrides)
    return payload


def _first_error(
    exc_info: pytest.ExceptionInfo[ValidationError],
) -> tuple[tuple[object, ...], str]:
    error = exc_info.value.errors()[0]
    return tuple(error["loc"]), str(error["type"])


def test_challenge_payload_validates_from_dict_and_json() -> None:
    from_dict = BulkPaymentRequest.model_validate(CHALLENGE_PAYLOAD)
    from_json = BulkPaymentRequest.model_validate_json(json.dumps(CHALLENGE_PAYLOAD))

    assert from_dict.payer_firm_uuid == PINECREST_UUID
    assert [item.amount_cents for item in from_dict.payments] == [625000, 580050, 120075]
    assert from_dict.total_amount_cents == 1_325_125
    assert from_json.total_amount_cents == 1_325_125
    assert [item.payee_firm_uuid for item in from_json.payments] == [
        NAIR_UUID,
        NAIR_UUID,
        LOPEZ_UUID,
    ]


def test_payment_item_exposes_amount_cents_property() -> None:
    item = PaymentItemRequest(amount="100.55", payee_firm_uuid=LOPEZ_UUID)

    assert item.amount_cents == 10055
    assert "amount_cents" not in item.model_dump()


def test_description_is_optional_empty_and_bounded() -> None:
    omitted = BulkPaymentRequest.model_validate(_payload())
    assert omitted.payments[0].description == ""

    empty = BulkPaymentRequest.model_validate(_payload(payments=[_payment(description="")]))
    assert empty.payments[0].description == ""

    max_length = "x" * MAX_DESCRIPTION_LENGTH
    accepted = BulkPaymentRequest.model_validate(
        _payload(payments=[_payment(description=max_length)])
    )
    assert accepted.payments[0].description == max_length


def test_description_with_null_byte_rejected() -> None:
    with pytest.raises(ValidationError, match=re.escape(ERR_DESCRIPTION_INVALID)):
        BulkPaymentRequest.model_validate(_payload(payments=[_payment(description="a\x00b")]))


@pytest.mark.parametrize(
    "description",
    ["line1\nline2\t", "Payment for 💸 services"],
)
def test_description_accepts_valid_utf8(description: str) -> None:
    request = BulkPaymentRequest.model_validate(
        _payload(payments=[_payment(description=description)])
    )

    assert request.payments[0].description == description


def test_payment_count_limit_accepts_maximum() -> None:
    payments = [_payment(amount="1") for _ in range(MAX_PAYMENTS_PER_REQUEST)]
    request = BulkPaymentRequest.model_validate(_payload(payments=payments))

    assert len(request.payments) == MAX_PAYMENTS_PER_REQUEST
    assert request.total_amount_cents == MAX_PAYMENTS_PER_REQUEST * 100


def test_amount_must_be_string() -> None:
    with pytest.raises(ValidationError) as exc_info:
        BulkPaymentRequest.model_validate(_payload(payments=[_payment(amount=1200.75)]))

    assert _first_error(exc_info) == (("payments", 0, "amount"), "string_type")


@pytest.mark.parametrize(
    ("amount", "message"),
    [
        ("0", ERR_AMOUNT_NOT_POSITIVE),
        ("10.999", ERR_AMOUNT_FORMAT),
    ],
)
def test_invalid_amount_strings_rejected_through_schema(amount: str, message: str) -> None:
    with pytest.raises(ValidationError, match=re.escape(message)):
        BulkPaymentRequest.model_validate(_payload(payments=[_payment(amount=amount)]))


def test_total_overflow_rejected() -> None:
    max_amount = "92233720368547758.07"
    payload = _payload(
        payments=[
            _payment(amount=max_amount, payee_firm_uuid=str(LOPEZ_UUID)),
            _payment(amount=max_amount, payee_firm_uuid=str(NAIR_UUID)),
        ]
    )

    with pytest.raises(ValidationError, match=re.escape(ERR_TOTAL_OVERFLOW)):
        BulkPaymentRequest.model_validate(payload)


def test_invalid_payer_uuid_rejected() -> None:
    with pytest.raises(ValidationError) as exc_info:
        BulkPaymentRequest.model_validate(_payload(payer_firm_uuid="not-a-uuid"))

    assert _first_error(exc_info) == (("payer_firm_uuid",), "uuid_parsing")


def test_invalid_payee_uuid_rejected() -> None:
    with pytest.raises(ValidationError) as exc_info:
        BulkPaymentRequest.model_validate(
            _payload(payments=[_payment(payee_firm_uuid="not-a-uuid")])
        )

    assert _first_error(exc_info) == (("payments", 0, "payee_firm_uuid"), "uuid_parsing")


def test_missing_payer_rejected() -> None:
    with pytest.raises(ValidationError) as exc_info:
        BulkPaymentRequest.model_validate({"payments": [_payment()]})

    assert _first_error(exc_info) == (("payer_firm_uuid",), "missing")


def test_unknown_root_field_rejected() -> None:
    with pytest.raises(ValidationError) as exc_info:
        BulkPaymentRequest.model_validate(_payload(unexpected="value"))

    assert _first_error(exc_info) == (("unexpected",), "extra_forbidden")


def test_response_from_attributes() -> None:
    response = BulkPaymentResponse.model_validate(
        SimpleNamespace(total_amount_cents=150075, payments_created=2)
    )

    assert response.status == "created"
    assert response.total_amount_cents == 150075
    assert response.payments_created == 2
