"""Bearer-token auth (contract §1). Only ``GET /health`` is public."""

from __future__ import annotations

import structlog
from fastapi import Request

from santro.api.errors import SantroError
from santro.config.token import tokens_match

log = structlog.get_logger(__name__)


def bearer_token(header: str | None) -> str | None:
    if not header:
        return None
    scheme, _, token = header.partition(" ")
    if scheme.lower() != "bearer":
        return None
    return token.strip() or None


def require_token(request: Request) -> None:
    expected: str = request.app.state.services.token
    if not tokens_match(bearer_token(request.headers.get("authorization")), expected):
        # Never the token itself: just that a caller on this PC tried without the right one.
        log.warning(
            "auth.rejected",
            path=request.url.path,
            method=request.method,
            had_token=bool(request.headers.get("authorization")),
        )
        raise SantroError("unauthorized", "Missing or invalid bearer token")
