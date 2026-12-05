"""Contract error handling: ``SantroError`` → ``{"error": ApiError}`` with the §3 HTTP status.

Also the outermost ASGI layer: it refuses any ``Host`` but loopback (DNS rebinding), stamps
``X-Santro-Contract`` and the security headers on every HTTP response, and turns crashes into a
JSON ``internal`` error (never a stack trace).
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
    SECURITY_HEADERS,
    ApiError,
    ErrorCode,
    ErrorResponse,
    host_allowed,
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
    """Outermost ASGI layer: loopback ``Host`` only, contract + security headers on every
    response, JSON 500 for crashes."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return
        if not host_allowed(_header(scope, b"host")):
            await _refuse_host(scope, receive, send)
            return
        if scope["type"] == "websocket":
            await self.app(scope, receive, send)
            return
        started = False

        async def send_with_header(message: Message) -> None:
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
                message["headers"] = stamp_headers(list(message.get("headers", [])))
            await send(message)

        try:
            await self.app(scope, receive, send_with_header)
        except Exception:
            log.exception("api.unhandled", path=scope.get("path"))
            if started:
                raise
            response = error_response(ApiError(code="internal", message="Internal server error"))
            await response(scope, receive, send_with_header)


def stamp_headers(headers: list[tuple[bytes, bytes]]) -> list[tuple[bytes, bytes]]:
    """Add ``X-Santro-Contract`` and the contract's security headers to a response."""
    present = {name.lower() for name, _ in headers}
    headers.append((CONTRACT_HEADER.lower().encode(), CONTRACT_VERSION.encode()))
    for name, value in SECURITY_HEADERS:
        if name.encode() not in present:
            headers.append((name.encode(), value.encode()))
    return headers


def _header(scope: Scope, name: bytes) -> str | None:
    for key, value in scope.get("headers", []):
        if key.lower() == name:
            return bytes(value).decode("latin-1")
    return None


async def _refuse_host(scope: Scope, receive: Receive, send: Send) -> None:
    # Log the name only: a Host header is short and carries no secret.
    log.warning("api.host_rejected", host=(_header(scope, b"host") or "")[:100])
    if scope["type"] == "websocket":
        await send({"type": "websocket.close", "code": 1008})  # before accept → HTTP 403
        return
    response = error_response(ApiError(code="permission", message="Host not allowed"))
    response.headers.update({CONTRACT_HEADER: CONTRACT_VERSION, **dict(SECURITY_HEADERS)})
    await response(scope, receive, send)
