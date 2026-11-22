"""Contract error handling: ``SantroError`` → ``{"error": ApiError}`` with the §3 HTTP status.

Also the outermost ASGI layer that stamps ``X-Santro-Contract`` on every HTTP response and turns
crashes into a JSON ``internal`` error (never a stack trace).
"""

from __future__ import annotations

import structlog
from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import JsonValue, ValidationError
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from santro.api.schemas import (
    CONTRACT_HEADER,
    CONTRACT_VERSION,
    ERROR_HTTP_STATUS,
    ApiError,
    ErrorCode,
    ErrorResponse,
)

log = structlog.get_logger(__name__)


class SantroError(Exception):
    """An error with a contract ``ErrorCode``; safe to show to clients."""

    def __init__(self, code: ErrorCode, message: str, details: JsonValue | None = None) -> None:
        super().__init__(message)
        self.code: ErrorCode = code
        self.message = message
        self.details = details

    def to_api(self) -> ApiError:
        return ApiError(code=self.code, message=self.message, details=self.details)


def not_found(what: str, ident: str) -> SantroError:
    return SantroError("not_found", f"{what} {ident} not found")


def error_response(error: ApiError) -> JSONResponse:
    body = ErrorResponse(error=error).model_dump(mode="json")
    return JSONResponse(body, status_code=ERROR_HTTP_STATUS[error.code])


ERROR_RESPONSES: dict[int | str, dict[str, object]] = {
    "4XX": {"model": ErrorResponse, "description": "Client error (contract §3 ApiError)"},
    "5XX": {"model": ErrorResponse, "description": "Server error (contract §3 ApiError)"},
}
"""OpenAPI ``responses=`` for every router, so clients see the real error envelope."""


def _validation_details(errors: list[dict[str, object]]) -> JsonValue:
    cleaned = [
        {"loc": list(e.get("loc", ()) or ()), "msg": e.get("msg", ""), "type": e.get("type", "")}  # type: ignore[call-overload]
        for e in errors
    ]
    details: JsonValue = jsonable_encoder(cleaned)
    return details


def install_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(SantroError)
    async def _santro_error(_request: Request, exc: SantroError) -> JSONResponse:
        return error_response(exc.to_api())

    @app.exception_handler(RequestValidationError)
    async def _request_validation(_request: Request, exc: RequestValidationError) -> JSONResponse:
        return error_response(
            ApiError(
                code="validation_error",
                message="Request validation failed",
                details=_validation_details(list(exc.errors())),
            )
        )

    @app.exception_handler(ValidationError)
    async def _model_validation(_request: Request, exc: ValidationError) -> JSONResponse:
        return error_response(
            ApiError(
                code="validation_error",
                message="Validation failed",
                details=_validation_details([dict(e) for e in exc.errors()]),
            )
        )

    @app.exception_handler(StarletteHTTPException)
    async def _http_error(_request: Request, exc: StarletteHTTPException) -> JSONResponse:
        if exc.status_code == 401:
            return error_response(ApiError(code="unauthorized", message="Unauthorized"))
        return error_response(ApiError(code="not_found", message="Not found"))


class ContractMiddleware:
    """Outermost ASGI layer: contract header on every response + JSON 500 for crashes."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        started = False

        async def send_with_header(message: Message) -> None:
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
                headers = list(message.get("headers", []))
                headers.append((CONTRACT_HEADER.lower().encode(), CONTRACT_VERSION.encode()))
                message["headers"] = headers
            await send(message)

        try:
            await self.app(scope, receive, send_with_header)
        except Exception:
            log.exception("api.unhandled", path=scope.get("path"))
            if started:
                raise
            response = error_response(ApiError(code="internal", message="Internal server error"))
            await response(scope, receive, send_with_header)
