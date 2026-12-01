from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID

import pytest
from pydantic import ValidationError

from app.amounts import (
    ERR_AMOUNT_EMPTY,
    ERR_AMOUNT_FORMAT,
    ERR_AMOUNT_NOT_POSITIVE,
    ERR_TOTAL_OVERFLOW,
    MAX_TOTAL_AMOUNT_CENTS,
)
from app.api.schemas import (
    MAX_DESCRIPTION_LENGTH,
    MAX_PAYMENTS_PER_REQUEST,
    BulkPaymentRequest,
    BulkPaymentResponse,
    PaymentItemRequest,
)
from app.api.schemas.payments import ERR_DESCRIPTION_INVALID

PROJECT_ROOT = Path(__file__).resolve().parents[2]

PINECREST_UUID = UUID("3f1c9a2e-7b4d-4c1e-9a55-2d8e6f0b7c41")
LOPEZ_UUID = UUID("8b2e4c71-0d3a-4f6e-b1c9-5a7d2e9f4c10")
NAIR_UUID = UUID("e5f18b3c-2a9d-4c07-8e6b-1d4a7f9c3b25")

CHALLENGE_PAYLOAD: dict[str, object] = {
    "payer_firm_uuid": str(PINECREST_UUID),
    "payments": [
        {
            "amount": "1200.75",
            "payee_firm_uuid": str(LOPEZ_UUID),
            "description": "Bookkeeping cleanup, 3 clients",
        },
        {
            "amount": "300",
            "payee_firm_uuid": str(NAIR_UUID),
            "description": "Referral fee, 2 clients",
        },
    ],
}

INVALID_UUIDS: list[tuple[object, str]] = [
    ("", "uuid_parsing"),
    ("not-a-uuid", "uuid_parsing"),
    (f" {PINECREST_UUID}", "uuid_parsing"),
    (str(PINECREST_UUID)[:-1], "uuid_parsing"),
    ("z" * 32, "uuid_parsing"),
    # Non-string inputs fail Pydantic's UUID type check before parsing.
    (123, "uuid_type"),
    (None, "uuid_type"),
    (True, "uuid_type"),
]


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


def test_documented_limits() -> None:
    assert MAX_PAYMENTS_PER_REQUEST == 500
    assert MAX_DESCRIPTION_LENGTH == 500


def test_challenge_payload_validates_from_dict_and_json() -> None:
    from_dict = BulkPaymentRequest.model_validate(CHALLENGE_PAYLOAD)
    from_json = BulkPaymentRequest.model_validate_json(json.dumps(CHALLENGE_PAYLOAD))

    assert from_dict.payer_firm_uuid == PINECREST_UUID
    assert [item.amount_cents for item in from_dict.payments] == [120075, 30000]
    assert from_dict.total_amount_cents == 150075
    assert from_json.total_amount_cents == 150075
    assert [item.payee_firm_uuid for item in from_json.payments] == [LOPEZ_UUID, NAIR_UUID]


def test_payment_item_exposes_amount_cents_property() -> None:
    item = PaymentItemRequest(amount="100.55", payee_firm_uuid=LOPEZ_UUID)

    assert item.amount_cents == 10055
    assert "amount_cents" not in item.model_dump()


def test_uuid_strings_are_normalized() -> None:
    payload = _payload(
        payer_firm_uuid=str(PINECREST_UUID).upper(),
        payments=[_payment(payee_firm_uuid=str(LOPEZ_UUID).upper())],
    )

    request = BulkPaymentRequest.model_validate(payload)

    assert request.payer_firm_uuid == PINECREST_UUID
    assert request.payments[0].payee_firm_uuid == LOPEZ_UUID


def test_uuid_objects_are_accepted() -> None:
    payload = _payload(
        payer_firm_uuid=PINECREST_UUID,
        payments=[_payment(payee_firm_uuid=LOPEZ_UUID)],
    )

    request = BulkPaymentRequest.model_validate(payload)

    assert request.payer_firm_uuid == PINECREST_UUID
    assert request.payments[0].payee_firm_uuid == LOPEZ_UUID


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


def test_description_with_lone_surrogate_rejected() -> None:
    # Pydantic's strict string validation rejects non-UTF-8-encodable input
    # before the custom validator runs; either way it is a 422-class failure.
    with pytest.raises(ValidationError) as exc_info:
        BulkPaymentRequest.model_validate(_payload(payments=[_payment(description="\ud800")]))

    assert _first_error(exc_info) == (("payments", 0, "description"), "string_unicode")


def test_description_validator_encode_guard_rejects_lone_surrogate() -> None:
    # Pydantic rejects this earlier during model validation; call the
    # validator directly so the defensive encode check is exercised.
    with pytest.raises(ValueError, match=re.escape(ERR_DESCRIPTION_INVALID)):
        PaymentItemRequest._validate_description("\ud800")


@pytest.mark.parametrize(
    "description",
    ["line1\nline2\t", "Payment for 💸 services"],
)
def test_description_accepts_valid_utf8(description: str) -> None:
    request = BulkPaymentRequest.model_validate(
        _payload(payments=[_payment(description=description)])
    )

    assert request.payments[0].description == description


def test_payment_count_limits() -> None:
    one = BulkPaymentRequest.model_validate(_payload(payments=[_payment()]))
    assert len(one.payments) == 1

    payments = [_payment(amount="1") for _ in range(MAX_PAYMENTS_PER_REQUEST)]
    full = BulkPaymentRequest.model_validate(_payload(payments=payments))
    assert len(full.payments) == MAX_PAYMENTS_PER_REQUEST
    assert full.total_amount_cents == MAX_PAYMENTS_PER_REQUEST * 100


def test_self_payment_is_allowed() -> None:
    request = BulkPaymentRequest.model_validate(
        _payload(payments=[_payment(payee_firm_uuid=str(PINECREST_UUID))])
    )

    assert request.payer_firm_uuid == request.payments[0].payee_firm_uuid


def test_duplicate_payees_are_preserved() -> None:
    request = BulkPaymentRequest.model_validate(
        _payload(payments=[_payment(amount="100.00"), _payment(amount="250")])
    )

    assert [item.amount_cents for item in request.payments] == [10000, 25000]
    assert [item.payee_firm_uuid for item in request.payments] == [LOPEZ_UUID, LOPEZ_UUID]
    assert request.total_amount_cents == 35000


def test_models_are_frozen() -> None:
    request = BulkPaymentRequest.model_validate(_payload())

    with pytest.raises(ValidationError):
        request.payer_firm_uuid = LOPEZ_UUID
    with pytest.raises(ValidationError):
        request.payments[0].amount = "1"


def test_empty_payments_rejected() -> None:
    with pytest.raises(ValidationError) as exc_info:
        BulkPaymentRequest.model_validate(_payload(payments=[]))

    assert _first_error(exc_info) == (("payments",), "too_short")


def test_too_many_payments_rejected() -> None:
    payments = [_payment(amount="1") for _ in range(MAX_PAYMENTS_PER_REQUEST + 1)]

    with pytest.raises(ValidationError) as exc_info:
        BulkPaymentRequest.model_validate(_payload(payments=payments))

    assert _first_error(exc_info) == (("payments",), "too_long")


@pytest.mark.parametrize(("value", "error_type"), INVALID_UUIDS)
def test_invalid_payer_uuid_rejected(value: object, error_type: str) -> None:
    with pytest.raises(ValidationError) as exc_info:
        BulkPaymentRequest.model_validate(_payload(payer_firm_uuid=value))

    assert _first_error(exc_info) == (("payer_firm_uuid",), error_type)


@pytest.mark.parametrize(("value", "error_type"), INVALID_UUIDS)
def test_invalid_payee_uuid_rejected(value: object, error_type: str) -> None:
    with pytest.raises(ValidationError) as exc_info:
        BulkPaymentRequest.model_validate(_payload(payments=[_payment(payee_firm_uuid=value)]))

    assert _first_error(exc_info) == (("payments", 0, "payee_firm_uuid"), error_type)


@pytest.mark.parametrize(
    ("payload", "loc"),
    [
        ({"payments": [_payment()]}, ("payer_firm_uuid",)),
        ({"payer_firm_uuid": str(PINECREST_UUID)}, ("payments",)),
        (
            {
                "payer_firm_uuid": str(PINECREST_UUID),
                "payments": [{"payee_firm_uuid": str(LOPEZ_UUID)}],
            },
            ("payments", 0, "amount"),
        ),
        (
            {
                "payer_firm_uuid": str(PINECREST_UUID),
                "payments": [{"amount": "1"}],
            },
            ("payments", 0, "payee_firm_uuid"),
        ),
    ],
)
def test_missing_required_fields_rejected(
    payload: dict[str, object], loc: tuple[object, ...]
) -> None:
    with pytest.raises(ValidationError) as exc_info:
        BulkPaymentRequest.model_validate(payload)

    assert _first_error(exc_info) == (loc, "missing")


@pytest.mark.parametrize(
    ("payments", "loc", "error_type"),
    [
        ([_payment(amount=1200.75)], ("payments", 0, "amount"), "string_type"),
        ([_payment(amount=None)], ("payments", 0, "amount"), "string_type"),
        ([_payment(amount=True)], ("payments", 0, "amount"), "string_type"),
        ([_payment(amount=b"300")], ("payments", 0, "amount"), "string_type"),
        ([_payment(description=None)], ("payments", 0, "description"), "string_type"),
        ([_payment(description=123)], ("payments", 0, "description"), "string_type"),
        ("invalid", ("payments",), "list_type"),
        ({}, ("payments",), "list_type"),
    ],
)
def test_wrong_field_types_rejected(
    payments: object, loc: tuple[object, ...], error_type: str
) -> None:
    with pytest.raises(ValidationError) as exc_info:
        BulkPaymentRequest.model_validate(_payload(payments=payments))

    assert _first_error(exc_info) == (loc, error_type)


@pytest.mark.parametrize(
    ("amount", "message"),
    [
        ("0", ERR_AMOUNT_NOT_POSITIVE),
        ("-10", ERR_AMOUNT_FORMAT),
        ("10.999", ERR_AMOUNT_FORMAT),
        ("1e3", ERR_AMOUNT_FORMAT),
        ("abc", ERR_AMOUNT_FORMAT),
        (" 100 ", ERR_AMOUNT_FORMAT),
        ("007.50", ERR_AMOUNT_FORMAT),
        ("1,000", ERR_AMOUNT_FORMAT),
        ("", ERR_AMOUNT_EMPTY),
    ],
)
def test_invalid_amounts_rejected_through_schema(amount: str, message: str) -> None:
    payload = _payload(payments=[_payment(amount=amount)])

    with pytest.raises(ValidationError, match=re.escape(message)):
        BulkPaymentRequest.model_validate(payload)


def test_description_too_long_rejected() -> None:
    too_long = "x" * (MAX_DESCRIPTION_LENGTH + 1)

    with pytest.raises(ValidationError) as exc_info:
        BulkPaymentRequest.model_validate(_payload(payments=[_payment(description=too_long)]))

    assert _first_error(exc_info) == (("payments", 0, "description"), "string_too_long")


def test_unknown_root_field_rejected() -> None:
    with pytest.raises(ValidationError) as exc_info:
        BulkPaymentRequest.model_validate(_payload(unexpected="value"))

    assert _first_error(exc_info) == (("unexpected",), "extra_forbidden")


def test_unknown_item_field_rejected() -> None:
    with pytest.raises(ValidationError) as exc_info:
        BulkPaymentRequest.model_validate(_payload(payments=[_payment(note="value")]))

    assert _first_error(exc_info) == (("payments", 0, "note"), "extra_forbidden")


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


def test_response_defaults_and_integer_serialization() -> None:
    response = BulkPaymentResponse(total_amount_cents=150075, payments_created=2)

    assert response.status == "created"

    dumped = response.model_dump()
    assert dumped == {
        "status": "created",
        "total_amount_cents": 150075,
        "payments_created": 2,
    }
    assert type(dumped["total_amount_cents"]) is int
    assert type(dumped["payments_created"]) is int

    parsed = json.loads(response.model_dump_json())
    assert parsed == {
        "status": "created",
        "total_amount_cents": 150075,
        "payments_created": 2,
    }
    assert type(parsed["total_amount_cents"]) is int
    assert type(parsed["payments_created"]) is int


def test_response_from_attributes() -> None:
    response = BulkPaymentResponse.model_validate(
        SimpleNamespace(total_amount_cents=150075, payments_created=2)
    )

    assert response.status == "created"
    assert response.total_amount_cents == 150075
    assert response.payments_created == 2


@pytest.mark.parametrize(
    "payload",
    [
        {"total_amount_cents": 1.5, "payments_created": 1},
        {"total_amount_cents": True, "payments_created": 1},
        {"total_amount_cents": "150075", "payments_created": 1},
        {"total_amount_cents": 0, "payments_created": 1},
        {"total_amount_cents": -1, "payments_created": 1},
        {"total_amount_cents": MAX_TOTAL_AMOUNT_CENTS + 1, "payments_created": 1},
        {"total_amount_cents": 100, "payments_created": 0},
        {"total_amount_cents": 100, "payments_created": -1},
        {"total_amount_cents": 100, "payments_created": MAX_PAYMENTS_PER_REQUEST + 1},
        {"total_amount_cents": 100, "payments_created": 1, "status": "ok"},
        {"total_amount_cents": 100, "payments_created": 1, "extra": "value"},
    ],
)
def test_invalid_responses_rejected(payload: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        BulkPaymentResponse.model_validate(payload)


def test_schemas_import_without_database_url() -> None:
    env = os.environ.copy()
    env.pop("DATABASE_URL", None)
    env["PYTHONPATH"] = str(PROJECT_ROOT)

    code = (
        "import sys\n"
        "from app.amounts import parse_amount_to_cents\n"
        "from app.api.schemas import BulkPaymentRequest, BulkPaymentResponse\n"
        "assert parse_amount_to_cents('300') == 30000\n"
        "response = BulkPaymentResponse(total_amount_cents=1, payments_created=1)\n"
        "assert response.status == 'created'\n"
        "assert 'app.db.session' not in sys.modules\n"
        "assert 'app.main' not in sys.modules\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=PROJECT_ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout == ""
