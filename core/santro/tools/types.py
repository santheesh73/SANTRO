"""Tool types shared by the brain and the tool layer.

:class:`ToolExecutor` is the seam: the Tool Gateway (MCP servers via the registry, plus in-process
dev tools) implements it; the brain only talks to the gateway.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Protocol

from pydantic import JsonValue

from santro.api.schemas import Tier, Tool

DEFAULT_TOOL_TIMEOUT_S = 30.0
MAX_RESULT_CHARS = 8000


@dataclass(frozen=True, slots=True)
class ToolSpec:
    name: str
    description: str
    tier: Tier
    parameters: dict[str, Any]
    untrusted_output: bool = False
    timeout_s: float = DEFAULT_TOOL_TIMEOUT_S
    sends: tuple[str, ...] = ()
    """Arguments that leave the PC (a web address, a search query, text typed into a page)."""

    @property
    def server(self) -> str:
        return self.name.split(".", 1)[0]

    def to_openai(self) -> dict[str, Any]:
        """Function-calling definition. Dots aren't allowed in function names everywhere, so the
        LLM sees ``server__tool``; :func:`llm_name` / :func:`tool_name` convert."""
        return {
            "type": "function",
            "function": {
                "name": llm_name(self.name),
                "description": self.description,
                "parameters": self.parameters,
            },
        }

    def to_contract(self, *, enabled: bool = True) -> Tool:
        return Tool(
            name=self.name,
            server=self.server,
            description=self.description,
            tier=self.tier,
            untrusted_output=self.untrusted_output,
            enabled=enabled,
            input_schema=self.parameters,
        )


def llm_name(tool: str) -> str:
    return tool.replace(".", "__")


def tool_name(llm: str) -> str:
    return llm.replace("__", ".", 1)


@dataclass(frozen=True, slots=True)
class ToolResult:
    """What a tool returned: text for the model plus a ≤280-char summary for humans."""

    content: str
    summary: str | None = None


class ToolArgsError(Exception):
    """Arguments failed validation; ``message`` is fed back to the model for a retry."""


class ToolExecutor(Protocol):
    def specs(self) -> list[ToolSpec]: ...

    def spec(self, name: str) -> ToolSpec | None: ...

    def validate(self, name: str, args: dict[str, Any]) -> dict[str, JsonValue]: ...

    async def invoke(self, name: str, args: dict[str, JsonValue]) -> ToolResult: ...


def parse_arguments(raw: str) -> dict[str, Any]:
    """Parse model-produced JSON arguments; raises :class:`ToolArgsError` with a clear reason."""
    try:
        value = json.loads(raw or "{}")
    except json.JSONDecodeError as exc:
        raise ToolArgsError(f"Arguments are not valid JSON ({exc.msg} at char {exc.pos})") from exc
    if not isinstance(value, dict):
        raise ToolArgsError("Arguments must be a JSON object")
    return value


def clip(text: str, limit: int = MAX_RESULT_CHARS) -> str:
    return (
        text if len(text) <= limit else text[:limit] + f"\n…[truncated {len(text) - limit} chars]"
    )
