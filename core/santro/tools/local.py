"""In-process tools (tests and embedding). Production tools are MCP servers (registry)."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, JsonValue, ValidationError

from santro.api.errors import SantroError
from santro.api.schemas import Tier
from santro.tools.types import DEFAULT_TOOL_TIMEOUT_S, ToolArgsError, ToolResult, ToolSpec

ToolFn = Callable[[BaseModel], Awaitable[ToolResult]]


@dataclass(frozen=True, slots=True)
class _LocalTool:
    spec: ToolSpec
    model: type[BaseModel]
    fn: ToolFn


class LocalTools:
    """In-process tools (dev/testing). Argument models double as the JSON Schema."""

    def __init__(self) -> None:
        self._tools: dict[str, _LocalTool] = {}

    def register(
        self,
        name: str,
        *,
        description: str,
        tier: Tier,
        model: type[BaseModel],
        fn: ToolFn,
        untrusted_output: bool = False,
        timeout_s: float = DEFAULT_TOOL_TIMEOUT_S,
        sends: tuple[str, ...] = (),
    ) -> None:
        schema = model.model_json_schema()
        schema.pop("title", None)
        spec = ToolSpec(
            name=name,
            description=description,
            tier=tier,
            parameters=schema,
            untrusted_output=untrusted_output,
            timeout_s=timeout_s,
            sends=sends,
        )
        self._tools[name] = _LocalTool(spec=spec, model=model, fn=fn)

    def specs(self) -> list[ToolSpec]:
        return [t.spec for t in self._tools.values()]

    def spec(self, name: str) -> ToolSpec | None:
        tool = self._tools.get(name)
        return tool.spec if tool else None

    def validate(self, name: str, args: dict[str, Any]) -> dict[str, JsonValue]:
        tool = self._tools.get(name)
        if tool is None:
            raise ToolArgsError(f"Unknown tool {name!r}")
        try:
            validated = tool.model.model_validate(args)
        except ValidationError as exc:
            problems = "; ".join(
                f"{'.'.join(str(p) for p in e['loc']) or 'arguments'}: {e['msg']}"
                for e in exc.errors()
            )
            raise ToolArgsError(problems) from exc
        dumped: dict[str, JsonValue] = validated.model_dump(mode="json")
        return dumped

    async def invoke(self, name: str, args: dict[str, JsonValue]) -> ToolResult:
        tool = self._tools.get(name)
        if tool is None:
            raise SantroError("not_found", f"Tool {name} is not installed")
        return await tool.fn(tool.model.model_validate(args))
