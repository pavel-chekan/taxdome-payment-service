from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette import status

from app.exceptions import (
    DomainError,
    InsufficientFundsError,
    PayeeNotFoundError,
    PayerNotFoundError,
)

logger = logging.getLogger(__name__)

CODE_VALIDATION_ERROR = "validation_error"
CODE_PAYER_NOT_FOUND = "payer_not_found"
CODE_PAYEE_NOT_FOUND = "payee_not_found"
CODE_INSUFFICIENT_FUNDS = "insufficient_funds"
CODE_INTERNAL_ERROR = "internal_error"

MESSAGE_VALIDATION_ERROR = "Invalid request payload"
MESSAGE_PAYER_NOT_FOUND = "Payer firm not found"
MESSAGE_PAYEE_NOT_FOUND = "One or more payee firms were not found"
MESSAGE_INSUFFICIENT_FUNDS = "Insufficient balance"
MESSAGE_INTERNAL_ERROR = "Internal server error"

UNPROCESSABLE_STATUS = status.HTTP_422_UNPROCESSABLE_CONTENT


def build_error_body(
    *,
    code: str,
    message: str,
    **extra: Any,
) -> dict[str, dict[str, Any]]:
    return {"detail": {"code": code, "message": message, **extra}}


def build_internal_error_body() -> dict[str, dict[str, Any]]:
    return build_error_body(
        code=CODE_INTERNAL_ERROR,
        message=MESSAGE_INTERNAL_ERROR,
    )


def _normalize_loc_part(part: Any) -> str | int:
    if isinstance(part, int) and not isinstance(part, bool):
        return part
    return str(part)


def format_validation_errors(
    errors: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    formatted: list[dict[str, Any]] = []

    for error in errors:
        loc = [_normalize_loc_part(part) for part in error.get("loc", ())]
        msg = str(error.get("msg") or "Invalid value").removeprefix("Value error, ")
        error_type = str(error.get("type") or "value_error")
        formatted.append({"loc": loc, "msg": msg, "type": error_type})

    return formatted


def map_domain_error(exc: DomainError) -> tuple[int, dict[str, Any]] | None:
    if isinstance(exc, PayerNotFoundError):
        return status.HTTP_404_NOT_FOUND, build_error_body(
            code=CODE_PAYER_NOT_FOUND,
            message=MESSAGE_PAYER_NOT_FOUND,
            payer_firm_uuid=str(exc.payer_firm_uuid),
        )

    if isinstance(exc, PayeeNotFoundError):
        return UNPROCESSABLE_STATUS, build_error_body(
            code=CODE_PAYEE_NOT_FOUND,
            message=MESSAGE_PAYEE_NOT_FOUND,
            missing_payee_uuids=[str(payee_uuid) for payee_uuid in exc.missing_payee_uuids],
        )

    if isinstance(exc, InsufficientFundsError):
        return UNPROCESSABLE_STATUS, build_error_body(
            code=CODE_INSUFFICIENT_FUNDS,
            message=MESSAGE_INSUFFICIENT_FUNDS,
            required_cents=exc.required_cents,
            available_cents=exc.available_cents,
        )

    return None


def handle_validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
    errors = format_validation_errors(exc.errors())
    logger.info(
        "Request validation failed on %s %s (%d errors)",
        request.method,
        request.url.path,
        len(errors),
    )

    return JSONResponse(
        status_code=UNPROCESSABLE_STATUS,
        content=build_error_body(
            code=CODE_VALIDATION_ERROR,
            message=MESSAGE_VALIDATION_ERROR,
            errors=errors,
        ),
    )


def handle_domain_error(request: Request, exc: DomainError) -> JSONResponse:
    mapped = map_domain_error(exc)
    if mapped is None:
        raise exc

    status_code, body = mapped
    logger.info(
        "Domain error on %s %s: code=%s status=%s",
        request.method,
        request.url.path,
        body["detail"]["code"],
        status_code,
    )

    return JSONResponse(status_code=status_code, content=body)


def handle_unexpected_error(request: Request, exc: Exception) -> JSONResponse:
    logger.exception(
        "Unhandled exception on %s %s",
        request.method,
        request.url.path,
        exc_info=exc,
    )

    return JSONResponse(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        content=build_internal_error_body(),
    )


def register_exception_handlers(application: FastAPI) -> None:
    application.add_exception_handler(RequestValidationError, handle_validation_error)
    application.add_exception_handler(DomainError, handle_domain_error)
    application.add_exception_handler(Exception, handle_unexpected_error)
