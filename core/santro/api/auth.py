"""Bearer-token auth (contract §1). Only ``GET /health`` is public."""

from __future__ import annotations

from fastapi import Request

from santro.api.errors import SantroError
from santro.config.token import tokens_match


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
        raise SantroError("unauthorized", "Missing or invalid bearer token")
