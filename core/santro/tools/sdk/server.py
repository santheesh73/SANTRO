"""``ToolServer``: declare tools once; run them over MCP stdio or call them directly in tests."""

from __future__ import annotations

import asyncio
import functools
import inspect
import re
import typing
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any, Final

from pydantic import BaseModel, ConfigDict, ValidationError, create_model
from pydantic.fields import FieldInfo

from santro.api.schemas import Settings
from santro.tools.sdk.context import ToolContext
from santro.tools.sdk.errors import ToolError

META_KEY: Final = "santro"
DEFAULT_TIMEOUT_S: Final = 30.0
_NAME = re.compile(r"^[a-z][a-z0-9_]*$")

ToolFn = Callable[..., Awaitable[Any]]


class Tier(StrEnum):
    """Contract §3 risk tiers. The gateway enforces them; servers only declare them honestly."""

    READ = "read"
    SAFE = "safe"
    WRITE = "write"
    DANGEROUS = "dangerous"


@dataclass(frozen=True, slots=True)
class ToolDefinition:
    server: str
    name: str
    description: str
    tier: Tier
    untrusted_output: bool
    timeout_s: float
    sends: tuple[str, ...]
    fn: ToolFn
    arguments: type[BaseModel]
    """Pydantic model of the arguments (built from the signature, ``ctx`` excluded)."""

    @property
    def full_name(self) -> str:
        return f"{self.server}.{self.name}"

    def meta(self) -> dict[str, Any]:
        return {
            META_KEY: {
                "tier": self.tier.value,
                "untrusted_output": self.untrusted_output,
                "timeout_s": self.timeout_s,
                "sends": list(self.sends),
            }
        }


def _arguments_model(fn: ToolFn, model_name: str) -> type[BaseModel]:
    hints = typing.get_type_hints(fn, include_extras=True)
    fields: dict[str, Any] = {}
    for index, (name, param) in enumerate(inspect.signature(fn).parameters.items()):
        if index == 0:
            continue  # ctx
        if param.kind in (param.VAR_POSITIONAL, param.VAR_KEYWORD):
            raise TypeError(f"{fn.__name__}: *args/**kwargs are not supported in tools")
        annotation = hints.get(name, Any)
        default = param.default
        if default is inspect.Parameter.empty:
            fields[name] = (annotation, ...)
        elif isinstance(default, FieldInfo):
            fields[name] = (annotation, default)
        else:
            fields[name] = (annotation, default)
    model: type[BaseModel] = create_model(
        model_name, __config__=ConfigDict(extra="forbid"), **fields
    )
    return model


class ToolServer:
    """A named group of tools (``notes`` → ``notes.create``, ``notes.list`` …)."""

    def __init__(self, name: str) -> None:
        if not _NAME.match(name):
            raise ValueError(f"server name must be snake_case: {name!r}")
        self.name = name
        self._tools: dict[str, ToolDefinition] = {}

    # ------------------------------------------------------------------ declaring

    def tool(
        self,
        *,
        tier: Tier | str,
        description: str,
        untrusted_output: bool = False,
        timeout_s: float = DEFAULT_TIMEOUT_S,
        name: str | None = None,
        sends: Sequence[str] = (),
    ) -> Callable[[ToolFn], ToolFn]:
        """Register an ``async def fn(ctx: ToolContext, ...)`` function as ``<server>.<name>``.

        ``name`` defaults to the function name; pass it to expose e.g. ``list`` without shadowing
        the builtin in your module (``@server.tool(name="list") async def list_items(...)``).

        ``sends`` names the arguments that leave the PC for a place outside the user's own
        accounts: a web address, a search query, a value typed into a web page.
        """
        tier_value = Tier(tier)
        if not description.strip():
            raise ValueError("tools need a one-sentence description for the LLM")

        def decorator(fn: ToolFn) -> ToolFn:
            if not inspect.iscoroutinefunction(fn):
                raise TypeError(f"{fn.__name__}: tools must be async functions")
            tool_name = name or fn.__name__
            if not _NAME.match(tool_name):
                raise ValueError(f"tool names must be snake_case: {tool_name!r}")
            params = list(inspect.signature(fn).parameters)
            if not params or params[0] != "ctx":
                raise TypeError(f"{fn.__name__}: the first parameter must be `ctx: ToolContext`")
            if tool_name in self._tools:
                raise ValueError(f"duplicate tool {self.name}.{tool_name}")
            if unknown := set(sends) - set(params[1:]):
                raise ValueError(f"{tool_name}: sends names no argument {sorted(unknown)}")
            self._tools[tool_name] = ToolDefinition(
                server=self.name,
                name=tool_name,
                description=description.strip(),
                tier=tier_value,
                untrusted_output=untrusted_output,
                timeout_s=timeout_s,
                sends=tuple(sends),
                fn=fn,
                arguments=_arguments_model(fn, f"{self.name}_{tool_name}_args"),
            )
            return fn

        return decorator

    def definitions(self) -> list[ToolDefinition]:
        return list(self._tools.values())

    # ------------------------------------------------------------------ running

    async def _invoke(
        self, definition: ToolDefinition, ctx: ToolContext, arguments: dict[str, Any]
    ) -> Any:
        try:
            async with asyncio.timeout(definition.timeout_s):
                return await definition.fn(ctx, **arguments)
        except TimeoutError as exc:
            raise ToolError(
                "timeout", f"{definition.full_name} timed out after {definition.timeout_s:g} s"
            ) from exc

    def build_mcp(self, ctx: ToolContext) -> Any:
        """An ``MCPServer`` exposing every tool, with ``ctx`` injected and errors mapped."""
        from mcp.server.mcpserver import MCPServer
        from mcp.server.mcpserver.exceptions import ToolError as McpToolError

        app = MCPServer(self.name)
        for definition in self._tools.values():
            signature = inspect.signature(definition.fn)
            hints = typing.get_type_hints(definition.fn, include_extras=True)
            params = [
                p.replace(annotation=hints.get(n, p.annotation))
                for i, (n, p) in enumerate(signature.parameters.items())
                if i > 0
            ]

            def make_wrapper(d: ToolDefinition = definition) -> ToolFn:
                @functools.wraps(d.fn)
                async def wrapper(**kwargs: Any) -> Any:
                    try:
                        return await self._invoke(d, ctx, kwargs)
                    except ToolError as exc:
                        raise McpToolError(exc.to_wire()) from exc

                return wrapper

            exposed = make_wrapper()
            exposed.__signature__ = signature.replace(  # type: ignore[attr-defined]
                parameters=params, return_annotation=hints.get("return", signature.empty)
            )
            exposed.__annotations__ = {
                k: v for k, v in hints.items() if k != next(iter(signature.parameters))
            }
            del exposed.__wrapped__  # type: ignore[attr-defined]  # use our signature
            app.tool(
                name=definition.name,
                description=definition.description,
                meta=definition.meta(),
            )(exposed)
        return app

    def run(self) -> None:
        """Serve over MCP stdio (the core spawns ``python -m <module>``)."""
        from santro.config.paths import get_paths
        from santro.observability import configure_logging

        paths = get_paths()
        # stdout carries the MCP protocol: log to the file only, never to the console.
        configure_logging(paths.logs, console=False)
        ctx = ToolContext(self.name)
        self.build_mcp(ctx).run()

    # ------------------------------------------------------------------ testing

    def testing_client(
        self, *, home: Path | None = None, settings: Settings | None = None
    ) -> TestingClient:
        """Call tools directly (no MCP, no subprocess) with real argument validation."""
        return TestingClient(self, ToolContext(self.name, home=home, settings=settings))


class TestingClient:
    """``await client.call("create", title="x", body="y")`` → the tool's return value."""

    __test__ = False  # not a pytest test class

    def __init__(self, server: ToolServer, ctx: ToolContext) -> None:
        self.server = server
        self.ctx = ctx

    def definition(self, name: str) -> ToolDefinition:
        short = name.removeprefix(f"{self.server.name}.")
        for definition in self.server.definitions():
            if definition.name == short:
                return definition
        raise ToolError("not_found", f"Tool {self.server.name}.{short} does not exist")

    async def call(self, name: str, /, **arguments: Any) -> Any:
        definition = self.definition(name)
        try:
            validated = definition.arguments.model_validate(arguments)
        except ValidationError as exc:
            raise ToolError("invalid_args", str(exc)) from exc
        values = {field: getattr(validated, field) for field in type(validated).model_fields}
        return await self.server._invoke(definition, self.ctx, values)

    async def aclose(self) -> None:
        await self.ctx.aclose()
