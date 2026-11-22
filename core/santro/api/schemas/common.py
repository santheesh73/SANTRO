"""Shared primitives for the contract models (contract §2).

Timestamps serialize as ISO 8601 UTC with millisecond precision and a ``Z`` suffix.
IDs are ULIDs with a type prefix (``ses_``, ``msg_`` …).
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated, Final, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, PlainSerializer, WithJsonSchema
from ulid import ULID

CONTRACT_VERSION: Final = "1.0.0"
CONTRACT_HEADER: Final = "X-Santro-Contract"
API_PREFIX: Final = "/api/v1"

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
