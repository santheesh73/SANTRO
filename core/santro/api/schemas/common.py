"""Shared primitives for the contract models (contract §2).

Timestamps serialize as ISO 8601 UTC with millisecond precision and a ``Z`` suffix.
IDs are ULIDs with a type prefix (``ses_``, ``msg_`` …).
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated, Final, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, PlainSerializer, WithJsonSchema
from ulid import ULID

CONTRACT_VERSION: Final = "1.10.0"
CONTRACT_HEADER: Final = "X-Santro-Contract"
API_PREFIX: Final = "/api/v1"

LOOPBACK_HOSTS: Final = frozenset({"127.0.0.1", "localhost", "[::1]"})
"""The only ``Host`` names the core (and the mock) answer, on any port (contract §1). Anything else
is a DNS-rebinding attempt: a web page whose own domain now points at 127.0.0.1."""

SECURITY_HEADERS: Final = (
    ("x-content-type-options", "nosniff"),
    ("cache-control", "no-store"),
    ("x-frame-options", "DENY"),
    ("referrer-policy", "no-referrer"),
)
"""Sent on every HTTP response (contract §1)."""


def host_allowed(host: str | None) -> bool:
    """Is this ``Host`` header one of :data:`LOOPBACK_HOSTS` (with or without a port)?"""
    if not host:
        return False
    value = host.strip().lower()
    if value.startswith("["):
        name = value[: value.find("]") + 1] if "]" in value else value
    else:
        name = value.rsplit(":", 1)[0] if value.count(":") == 1 else value
    return name in LOOPBACK_HOSTS


IdPrefix = Literal["ses", "msg", "run", "apr", "act", "fct", "ntf", "evt", "utt", "stp"]


def new_id(prefix: IdPrefix) -> str:
    """Return a new prefixed ULID, e.g. ``ses_01JD3…``."""
    return f"{prefix}_{ULID()}"


def utcnow() -> datetime:
    """Timezone-aware current UTC time."""
    return datetime.now(UTC)


def format_ts(value: datetime) -> str:
    """Format a datetime as contract §2 timestamp: ``2026-11-22T13:20:05.120Z``."""
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _ensure_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


UtcDatetime = Annotated[
    datetime,
    AfterValidator(_ensure_utc),
    PlainSerializer(format_ts, return_type=str, when_used="always"),
    WithJsonSchema({"type": "string", "format": "date-time"}),
]
"""A UTC datetime that serializes per contract §2."""


class ContractModel(BaseModel):
    """Base for every contract model: strict keys, enum values, no extras."""

    model_config = ConfigDict(extra="forbid", use_enum_values=True, populate_by_name=True)
