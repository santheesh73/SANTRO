"""Opaque offset cursors for ``Page<T>`` (contract §2)."""

from __future__ import annotations

import base64
from typing import Annotated

from fastapi import Query

from santro.api.errors import SantroError

LimitQuery = Annotated[int, Query(ge=1, le=200)]
DEFAULT_LIMIT = 50


def encode_cursor(offset: int) -> str:
    return base64.urlsafe_b64encode(f"o:{offset}".encode()).decode().rstrip("=")


def decode_cursor(cursor: str | None) -> int:
    if not cursor:
        return 0
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        raw = base64.urlsafe_b64decode(padded.encode()).decode()
        if not raw.startswith("o:"):
            raise ValueError(raw)
        offset = int(raw[2:])
        if offset < 0:
            raise ValueError(raw)
    except (ValueError, UnicodeDecodeError) as exc:
        raise SantroError("validation_error", "Invalid pagination cursor") from exc
    return offset


def next_cursor(offset: int, limit: int, fetched: int) -> str | None:
    """Cursor for the next page, given that ``limit + 1`` rows were requested."""
    return encode_cursor(offset + limit) if fetched > limit else None
