"""``ToolError`` — the only exception a tool should raise on purpose (contract §6)."""

from __future__ import annotations

import re
from typing import Final, Literal, get_args

ToolErrorCode = Literal[
    "not_found", "invalid_args", "permission", "unavailable", "timeout", "internal"
]
TOOL_ERROR_CODES: Final[frozenset[str]] = frozenset(get_args(ToolErrorCode))

_WIRE = re.compile(r"\[(?P<code>[a-z_]+)\] (?P<message>.*)", re.S)


class ToolError(Exception):
    """A failure the tool anticipated. ``message`` is shown to the model and the user."""

    def __init__(self, code: ToolErrorCode, message: str) -> None:
        if code not in TOOL_ERROR_CODES:
            raise ValueError(f"unknown ToolError code {code!r}")
        super().__init__(message)
        self.code: ToolErrorCode = code
        self.message = message

    def to_wire(self) -> str:
        """How the error travels inside the MCP error text: ``[code] message``."""
        return f"[{self.code}] {self.message}"

    @classmethod
    def from_wire(cls, text: str) -> ToolError | None:
        """Parse an MCP error text produced by :meth:`to_wire` (anywhere in the string)."""
        index = text.find("[")
        match = _WIRE.match(text[index:]) if index >= 0 else None
        if match is None or match["code"] not in TOOL_ERROR_CODES:
            return None
        return cls(match["code"], match["message"].strip())  # type: ignore[arg-type]
