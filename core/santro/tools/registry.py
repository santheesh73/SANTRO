"""Tool server registry: discover ``servers/*_server.py``, run each as an MCP stdio subprocess,
health-check it, restart it on crash (exponential backoff), and publish its tools.

Each server gets a supervisor task. A connection's MCP session lives entirely inside one
*owner* task (anyio contexts must be entered and exited in the same task); calls from other
tasks use the session while it is up.
"""

from __future__ import annotations

import asyncio
import contextlib
import importlib
import json
import os
import pkgutil
import sys
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

import structlog
from jsonschema import Draft202012Validator
from pydantic import JsonValue

from santro.api.errors import SantroError
from santro.api.schemas import Tier
from santro.api.schemas.models import ErrorCode
from santro.tools.catalog import ToolCatalog
from santro.tools.sdk import DEFAULT_TIMEOUT_S, META_KEY, ToolError
from santro.tools.types import ToolArgsError, ToolResult, ToolSpec

log = structlog.get_logger(__name__)

SERVERS_PACKAGE = "santro.tools.servers"
START_TIMEOUT_S = 30.0
HEALTH_INTERVAL_S = 30.0
PING_TIMEOUT_S = 5.0
TRANSPORT_MARGIN_S = 5.0
BACKOFF_START_S = 1.0
BACKOFF_MAX_S = 60.0
STABLE_UPTIME_S = 60.0
"""A server that ran this long before it died is restarted at once; one that keeps dying isn't."""

TOOL_ERROR_TO_API: dict[str, ErrorCode] = {
    "not_found": "not_found",
    "invalid_args": "validation_error",
    "permission": "permission",
    "unavailable": "unavailable",
    "timeout": "timeout",
    "internal": "internal",
}

ServerState = Literal["starting", "ready", "down", "stopped"]


@dataclass(frozen=True, slots=True)
class ServerSpec:
    name: str
    command: list[str]
    env: dict[str, str] = field(default_factory=dict)


def discover_servers(package: str = SERVERS_PACKAGE) -> list[ServerSpec]:
    """Every ``<name>_server`` module in ``package``, run as ``python -m <module>``."""
    module = importlib.import_module(package)
    specs: list[ServerSpec] = []
    for info in pkgutil.iter_modules(module.__path__):
        if info.name.startswith("_") or not info.name.endswith("_server"):
            continue
        name = info.name.removesuffix("_server")
        specs.append(ServerSpec(name, [sys.executable, "-m", f"{package}.{info.name}"]))
    return sorted(specs, key=lambda s: s.name)


def tool_spec(server: str, tool: Any) -> ToolSpec:
    """MCP ``Tool`` → :class:`ToolSpec`; unknown/missing tiers count as ``dangerous``."""
    meta = (getattr(tool, "meta", None) or {}).get(META_KEY, {})
    tier_raw = meta.get("tier", "dangerous")
    tier: Tier = tier_raw if tier_raw in ("read", "safe", "write", "dangerous") else "dangerous"
    schema = getattr(tool, "input_schema", None) or {"type": "object", "properties": {}}
    schema = {k: v for k, v in dict(schema).items() if k != "title"}
    return ToolSpec(
        name=f"{server}.{tool.name}",
        description=str(tool.description or "").strip(),
        tier=tier,
        parameters=schema,
        untrusted_output=bool(meta.get("untrusted_output", False)),
        timeout_s=float(meta.get("timeout_s", DEFAULT_TIMEOUT_S)),
        sends=tuple(str(name) for name in meta.get("sends", ())),
    )


def result_text(result: Any) -> str:
    """The model-facing text of a successful MCP ``CallToolResult``."""
    structured = getattr(result, "structured_content", None)
    if structured is not None:
        value = (
            structured.get("result", structured)
            if isinstance(structured, dict) and set(structured) == {"result"}
            else structured
        )
        return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    parts = [getattr(c, "text", "") for c in getattr(result, "content", []) or []]
    return "\n".join(p for p in parts if p)


def result_error(server: str, result: Any) -> SantroError:
    text = "\n".join(getattr(c, "text", "") for c in getattr(result, "content", []) or [])
    tool_error = ToolError.from_wire(text)
    if tool_error is not None:
        return SantroError(TOOL_ERROR_TO_API[tool_error.code], tool_error.message)
    return SantroError("internal", text.strip() or f"A {server} tool failed")


# ----------------------------------------------------------------------------- connection


class ServerConnection:
    def __init__(self, spec: ServerSpec, env: Mapping[str, str]) -> None:
        self.spec = spec
        self._env = env
        self.session: Any = None
        self.tools: list[Any] = []
        self.error: BaseException | None = None
        self._ready = asyncio.Event()
        self._stop = asyncio.Event()
        self.closed = asyncio.Event()
        self._task: asyncio.Task[None] | None = None

    @property
    def alive(self) -> bool:
        return self.session is not None and not self.closed.is_set()

    async def start(self) -> None:
        self._task = asyncio.create_task(self._own(), name=f"mcp:{self.spec.name}")
        try:
            await asyncio.wait_for(self._ready.wait(), START_TIMEOUT_S)
        except TimeoutError:
            await self.stop()
            raise SantroError("unavailable", f"{self.spec.name} server did not start") from None
        if self.session is None:
            raise SantroError(
                "unavailable", f"{self.spec.name} server failed to start: {self.error!r}"
            )

    async def _own(self) -> None:
        from mcp.client.session import ClientSession
        from mcp.client.stdio import StdioServerParameters, stdio_client

        params = StdioServerParameters(
            command=self.spec.command[0],
            args=self.spec.command[1:],
            env={**os.environ, **self._env, **self.spec.env},
        )
        try:
            async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
                await session.initialize()
                self.tools = await _list_all_tools(session)
                self.session = session
                self._ready.set()
                await self._stop.wait()
        except BaseException as exc:  # crash, broken pipe, cancellation
            self.error = exc
            if not isinstance(exc, asyncio.CancelledError | GeneratorExit):
                log.warning("tools.server_closed", server=self.spec.name, error=type(exc).__name__)
        finally:
            self.session = None
            self._ready.set()
            self.closed.set()

    async def call(self, tool: str, args: dict[str, JsonValue], timeout_s: float) -> Any:
        session = self.session
        if session is None:
            raise SantroError("unavailable", f"The {self.spec.name} tool server is not running")
        try:
            async with asyncio.timeout(timeout_s):
                return await session.call_tool(tool, args)
        except TimeoutError:
            raise SantroError(
                "timeout", f"{self.spec.name}.{tool} timed out after {timeout_s:g} s"
            ) from None
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            # The MCP session doesn't always surface a dead process to its owner task:
            # tear the connection down so the supervisor restarts the server.
            self._stop.set()
            raise SantroError(
                "unavailable", f"The {self.spec.name} tool server stopped unexpectedly"
            ) from exc

    async def ping(self) -> bool:
        session = self.session
        if session is None:
            return False
        try:
            async with asyncio.timeout(PING_TIMEOUT_S):
                await session.send_ping()
        except Exception:
            return False
        return True

    async def stop(self) -> None:
        self._stop.set()
        if self._task is not None:
            try:
                await asyncio.wait_for(asyncio.shield(self._task), 10)
            except (TimeoutError, Exception):
                self._task.cancel()
                with contextlib.suppress(BaseException):
                    await self._task


async def _list_all_tools(session: Any) -> list[Any]:
    tools: list[Any] = []
    cursor: str | None = None
    while True:
        if cursor is None:
            page = await session.list_tools()
        else:
            from mcp import types

            page = await session.list_tools(params=types.PaginatedRequestParams(cursor=cursor))
        tools += list(page.tools)
        cursor = getattr(page, "next_cursor", None)
        if not cursor:
            return tools


# ----------------------------------------------------------------------------- registry


class ToolRegistry:
    """A :class:`~santro.tools.types.ToolExecutor` over supervised MCP tool servers."""

    def __init__(
        self,
        catalog: ToolCatalog,
        servers: Sequence[ServerSpec],
        *,
        env: Mapping[str, str] | None = None,
        health_interval_s: float = HEALTH_INTERVAL_S,
    ) -> None:
        self._catalog = catalog
        self._servers = list(servers)
        self._env = dict(env or {})
        self._health_interval_s = health_interval_s
        self._connections: dict[str, ServerConnection] = {}
        self._specs: dict[str, ToolSpec] = {}
        self._validators: dict[str, Draft202012Validator] = {}
        self._supervisors: list[asyncio.Task[None]] = []
        self._stopping = False
        self.state: dict[str, ServerState] = {s.name: "starting" for s in self._servers}
        self.restarts: dict[str, int] = {s.name: 0 for s in self._servers}
        self._first_round = asyncio.Event()
        self._pending_first: set[str] = {s.name for s in self._servers}
        if not self._pending_first:
            self._first_round.set()

    # ------------------------------------------------------------------ lifecycle

    async def start(self) -> None:
        """Start supervisors in the background (the core doesn't wait for slow servers)."""
        for spec in self._servers:
            self._supervisors.append(
                asyncio.create_task(self._supervise(spec), name=f"supervise:{spec.name}")
            )

    async def wait_ready(self, timeout_s: float = START_TIMEOUT_S) -> None:
        """Wait until every server has made its first start attempt."""
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self._first_round.wait(), timeout_s)

    def _first_attempt_done(self, name: str) -> None:
        self._pending_first.discard(name)
        if not self._pending_first:
            self._first_round.set()

    async def _supervise(self, spec: ServerSpec) -> None:
        backoff = BACKOFF_START_S
        while not self._stopping:
            connection = ServerConnection(spec, self._env)
            self.state[spec.name] = "starting"
            try:
                await connection.start()
            except SantroError as exc:
                self.state[spec.name] = "down"
                log.warning("tools.server_start_failed", server=spec.name, error=exc.message)
                self._first_attempt_done(spec.name)
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, BACKOFF_MAX_S)
                continue
            self._connections[spec.name] = connection
            await self._register(spec.name, connection.tools)
            self.state[spec.name] = "ready"
            self._first_attempt_done(spec.name)
            ready_at = time.monotonic()
            log.info("tools.server_ready", server=spec.name, tools=len(connection.tools))
            await self._watch(connection)
            self._unregister(spec.name)
            self._connections.pop(spec.name, None)
            if self.stopping():
                break
            self.state[spec.name] = "down"
            self.restarts[spec.name] += 1
            if time.monotonic() - ready_at >= STABLE_UPTIME_S:
                backoff = BACKOFF_START_S
            log.warning("tools.server_restarting", server=spec.name, in_s=backoff)
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, BACKOFF_MAX_S)
        self.state[spec.name] = "stopped"

    async def _watch(self, connection: ServerConnection) -> None:
        """Return when the server dies or stops answering pings."""
        while not self._stopping:
            try:
                await asyncio.wait_for(connection.closed.wait(), self._health_interval_s)
                return
            except TimeoutError:
                if not await connection.ping():
                    log.warning("tools.server_unhealthy", server=connection.spec.name)
                    await connection.stop()
                    return

    def stopping(self) -> bool:
        return self._stopping

    async def stop(self) -> None:
        self._stopping = True
        for connection in list(self._connections.values()):
            await connection.stop()
        for task in self._supervisors:
            task.cancel()
        await asyncio.gather(*self._supervisors, return_exceptions=True)
        for name in self.state:
            self.state[name] = "stopped"

    # ------------------------------------------------------------------ catalog

    async def _register(self, server: str, tools: list[Any]) -> None:
        for tool in tools:
            spec = tool_spec(server, tool)
            self._specs[spec.name] = spec
            self._validators[spec.name] = Draft202012Validator(spec.parameters)
            await self._catalog.register(spec.to_contract())

    def _unregister(self, server: str) -> None:
        for name in [n for n in self._specs if n.split(".", 1)[0] == server]:
            self._specs.pop(name, None)
            self._validators.pop(name, None)
        self._catalog.unregister_server(server)

    # ------------------------------------------------------------------ ToolExecutor

    def specs(self) -> list[ToolSpec]:
        return list(self._specs.values())

    def spec(self, name: str) -> ToolSpec | None:
        return self._specs.get(name)

    def validate(self, name: str, args: dict[str, Any]) -> dict[str, JsonValue]:
        validator = self._validators.get(name)
        if validator is None:
            raise ToolArgsError(f"Unknown tool {name!r}")
        problems = [
            f"{'.'.join(str(p) for p in e.absolute_path) or 'arguments'}: {e.message}"
            for e in validator.iter_errors(args)
        ]
        if problems:
            raise ToolArgsError("; ".join(problems))
        return dict(args)

    async def invoke(self, name: str, args: dict[str, JsonValue]) -> ToolResult:
        server, _, tool = name.partition(".")
        spec = self._specs.get(name)
        connection = self._connections.get(server)
        if spec is None or connection is None:
            raise SantroError("unavailable", f"Tool {name} is not available right now")
        result = await connection.call(tool, args, spec.timeout_s + TRANSPORT_MARGIN_S)
        if getattr(result, "is_error", False):
            raise result_error(server, result)
        text = result_text(result)
        first_line = next((ln for ln in text.splitlines() if ln.strip()), "")
        return ToolResult(content=text, summary=first_line[:280] or f"{name} done")
