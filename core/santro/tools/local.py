"""In-process tools (development and tests). Production tools are MCP servers (registry)."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, JsonValue, ValidationError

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


class EchoArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str = Field(description="The text to echo back.", min_length=1, max_length=2000)


async def _echo(args: BaseModel) -> ToolResult:
    assert isinstance(args, EchoArgs)
    return ToolResult(content=args.text, summary=f"Echoed {len(args.text)} characters")


def dev_tools() -> LocalTools:
    """Temporary dev tool server (removed in P5 when real servers exist)."""
    tools = LocalTools()
    tools.register(
        "echo.say",
        description="Echo the given text back. Use only to test that tools work.",
        tier="read",
        model=EchoArgs,
        fn=_echo,
    )
    return tools
