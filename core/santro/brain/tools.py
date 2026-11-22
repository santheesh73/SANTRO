"""How the brain sees and calls tools.

:class:`ToolExecutor` is the seam between the brain and the tool layer. In P2 it is backed by
:class:`LocalTools` (in-process tools, currently only the temporary ``echo`` dev server); in P4 the
Tool Gateway implements the same protocol over MCP stdio servers, adding the trust layer.

:func:`run_tool` is the one code path that turns a validated tool call into an audited action:
tier resolution (with untrusted-origin escalation), approval, timeout, result, error mapping.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Protocol

from pydantic import BaseModel, ConfigDict, Field, JsonValue, ValidationError

from santro.api.errors import SantroError
from santro.api.schemas import TIER_ORDER, ApiError, Tier, Tool
from santro.api.schemas.models import ActionStatus
from santro.sessions.runs import RunContext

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


# ----------------------------------------------------------------------------- local tools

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


# ----------------------------------------------------------------------------- execution


def parse_arguments(raw: str) -> dict[str, Any]:
    """Parse model-produced JSON arguments; raises :class:`ToolArgsError` with a clear reason."""
    try:
        value = json.loads(raw or "{}")
    except json.JSONDecodeError as exc:
        raise ToolArgsError(f"Arguments are not valid JSON ({exc.msg} at char {exc.pos})") from exc
    if not isinstance(value, dict):
        raise ToolArgsError("Arguments must be a JSON object")
    return value


def effective_tier(tier: Tier, *, untrusted_origin: bool) -> Tier:
    """Contract §3: anything derived from untrusted content is at least ``write``."""
    if untrusted_origin and TIER_ORDER[tier] < TIER_ORDER["write"]:
        return "write"
    return tier


def needs_approval(tier: Tier) -> bool:
    return TIER_ORDER[tier] >= TIER_ORDER["write"]


def clip(text: str, limit: int = MAX_RESULT_CHARS) -> str:
    return (
        text if len(text) <= limit else text[:limit] + f"\n…[truncated {len(text) - limit} chars]"
    )


def approval_reason(spec: ToolSpec, args: dict[str, JsonValue]) -> str:
    return f"Santro wants to run {spec.name} ({spec.tier})."


def approval_preview(args: dict[str, JsonValue]) -> str:
    return clip(json.dumps(args, indent=2, ensure_ascii=False), 2000)


@dataclass(frozen=True, slots=True)
class ToolOutcome:
    ok: bool
    content: str
    """What the model sees (tool message content)."""
    status: ActionStatus
    """Final action status."""
    untrusted: bool = False
    error: ApiError | None = None


async def invoke_and_finish(
    ctx: RunContext,
    executor: ToolExecutor,
    spec: ToolSpec,
    action_id: str,
    args: dict[str, JsonValue],
) -> ToolOutcome:
    """Run an already-started (and, if needed, approved) action and record its outcome."""
    try:
        async with asyncio.timeout(spec.timeout_s):
            result = await executor.invoke(spec.name, args)
    except TimeoutError:
        error = ApiError(
            code="timeout", message=f"{spec.name} timed out after {spec.timeout_s:g} s"
        )
    except SantroError as exc:
        error = exc.to_api()
    except Exception as exc:
        error = ApiError(code="internal", message=f"{spec.name} failed ({type(exc).__name__})")
    else:
        await ctx.finish_action(action_id, "succeeded", summary=result.summary or result.content)
        return ToolOutcome(
            ok=True,
            content=clip(result.content),
            status="succeeded",
            untrusted=spec.untrusted_output,
        )
    await ctx.finish_action(action_id, "failed", error=error)
    return ToolOutcome(
        ok=False, content=f"Error ({error.code}): {error.message}", status="failed", error=error
    )


async def run_tool(
    ctx: RunContext,
    executor: ToolExecutor,
    name: str,
    args: dict[str, Any],
    *,
    untrusted_origin: bool = False,
) -> ToolOutcome:
    """Validate → start action → approve if needed → invoke → finish. Never raises for tool errors
    (cancellation propagates)."""
    spec = executor.spec(name)
    if spec is None:
        return ToolOutcome(
            ok=False,
            content=f"Error: the tool {name} is not installed.",
            status="failed",
            error=ApiError(code="not_found", message=f"Tool {name} is not installed"),
        )
    try:
        valid = executor.validate(name, args)
    except ToolArgsError as exc:
        return ToolOutcome(
            ok=False,
            content=f"Invalid arguments for {name}: {exc}",
            status="failed",
            error=ApiError(code="validation_error", message=str(exc)),
        )
    tier = effective_tier(spec.tier, untrusted_origin=untrusted_origin)
    action = await ctx.start_action(name, valid, tier, untrusted_origin=untrusted_origin)
    if needs_approval(tier):
        approval = await ctx.request_approval(
            action,
            tier="dangerous" if tier == "dangerous" else "write",
            reason=approval_reason(spec, valid),
            preview=approval_preview(valid),
            untrusted_origin=untrusted_origin,
        )
        if approval.status != "approved":
            status: ActionStatus = "denied" if approval.status == "denied" else "cancelled"
            await ctx.finish_action(action.id, status, summary=f"Approval {approval.status}")
            return ToolOutcome(
                ok=False,
                content=f"The user did not approve {name} (approval {approval.status}).",
                status=status,
            )
    return await invoke_and_finish(ctx, executor, spec, action.id, valid)
