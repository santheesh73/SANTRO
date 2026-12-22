"""The Tool Gateway: the only path from the brain to anything with side effects.

* Combines executors (MCP servers via the registry; in-process dev tools) behind one interface.
* Respects the user's per-tool toggles (``/tools``).
* Resolves the tier, escalating calls of untrusted origin to at least ``write`` (trust layer).
* Starts the audited ``Action``, creates the ``Approval`` for ``write``/``dangerous`` (app-only
  for ``dangerous`` and for anything of untrusted origin), and only then invokes the tool, with
  the tool's timeout. Every failure maps to a contract error code; results carry an
  ``untrusted`` flag so callers delimit them in the prompt and taint the run.

Two-phase API for the LangGraph agent (``prepare`` → interrupt → ``execute``) and a one-shot
``run`` for the fast path.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from typing import Any

import structlog
from pydantic import JsonValue

from santro.api.errors import SantroError
from santro.api.schemas import TIER_ORDER, ApiError, Tier
from santro.api.schemas.models import ActionStatus, ApprovalStatus
from santro.sessions.runs import RunContext
from santro.tools.catalog import ToolCatalog
from santro.tools.trust import TaintTracker, untrusted_block
from santro.tools.types import ToolArgsError, ToolExecutor, ToolResult, ToolSpec, clip

log = structlog.get_logger(__name__)


def effective_tier(tier: Tier, *, untrusted_origin: bool) -> Tier:
    """Contract §3: anything derived from untrusted content is at least ``write``."""
    if untrusted_origin and TIER_ORDER[tier] < TIER_ORDER["write"]:
        return "write"
    return tier


def needs_approval(tier: Tier) -> bool:
    return TIER_ORDER[tier] >= TIER_ORDER["write"]


def has_side_effects(tier: Tier) -> bool:
    return TIER_ORDER[tier] >= TIER_ORDER["write"]


def approval_reason(spec: ToolSpec, *, untrusted_origin: bool) -> str:
    if untrusted_origin:
        sends = " It sends the details below to a website." if spec.sends else ""
        return (
            f"Santro wants to run {spec.name} ({spec.tier}) after reading external content — "
            f"check that you asked for this.{sends}"
        )
    return f"Santro wants to run {spec.name} ({spec.tier})."


def approval_preview(args: dict[str, JsonValue]) -> str:
    return clip(json.dumps(args, indent=2, ensure_ascii=False), 2000)


@dataclass(frozen=True, slots=True)
class ToolOutcome:
    ok: bool
    content: str
    """What the model sees (tool message content; untrusted output already delimited)."""
    status: ActionStatus
    untrusted: bool = False
    raw: str = ""
    """Undelimited result text (for taint tracking)."""
    error: ApiError | None = None


@dataclass(frozen=True, slots=True)
class PreparedCall:
    """A validated, audited call waiting (if needed) for approval. Serialisable for checkpoints."""

    name: str
    args: dict[str, JsonValue]
    action_id: str | None = None
    approval_id: str | None = None
    untrusted_origin: bool = False
    error: str | None = None
    """Set when the call was rejected before starting (unknown tool, invalid args)."""

    def to_state(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_state(cls, data: dict[str, Any]) -> PreparedCall:
        return cls(**data)


class ToolGateway:
    def __init__(self, executors: Sequence[ToolExecutor], catalog: ToolCatalog) -> None:
        self._executors = list(executors)
        self._catalog = catalog

    # ------------------------------------------------------------------ ToolExecutor facade

    def _owner(self, name: str) -> tuple[ToolExecutor, ToolSpec] | None:
        for executor in self._executors:
            spec = executor.spec(name)
            if spec is not None:
                return executor, spec
        return None

    def specs(self) -> list[ToolSpec]:
        seen: dict[str, ToolSpec] = {}
        for executor in self._executors:
            for spec in executor.specs():
                seen.setdefault(spec.name, spec)
        return list(seen.values())

    def enabled_specs(self) -> list[ToolSpec]:
        return [s for s in self.specs() if self._catalog.is_enabled(s.name)]

    def spec(self, name: str) -> ToolSpec | None:
        owner = self._owner(name)
        return owner[1] if owner else None

    def available(self, name: str) -> bool:
        return self.spec(name) is not None and self._catalog.is_enabled(name)

    def validate(self, name: str, args: dict[str, Any]) -> dict[str, JsonValue]:
        owner = self._owner(name)
        if owner is None:
            raise ToolArgsError(f"Unknown tool {name!r}")
        return owner[0].validate(name, args)

    async def invoke(self, name: str, args: dict[str, JsonValue]) -> ToolResult:
        owner = self._owner(name)
        if owner is None:
            raise SantroError("not_found", f"Tool {name} is not installed")
        return await owner[0].invoke(name, args)

    # ------------------------------------------------------------------ policy

    async def prepare(
        self,
        ctx: RunContext,
        name: str,
        args: dict[str, Any],
        *,
        taint: TaintTracker | None = None,
    ) -> PreparedCall:
        """Validate, resolve the tier, start the action and create the approval (no waiting)."""
        spec = self.spec(name)
        if spec is None or not self._catalog.is_enabled(name):
            return PreparedCall(name=name, args={}, error=f"Unknown or disabled tool {name!r}.")
        try:
            valid = self.validate(name, args)
        except ToolArgsError as exc:
            return PreparedCall(name=name, args={}, error=f"Invalid arguments for {name}: {exc}")
        tracker = taint or TaintTracker()
        untrusted = tracker.untrusted_origin(
            valid,
            has_side_effects=has_side_effects(spec.tier),
            sends=spec.sends,
            user_text=ctx.content,
        )
        tier = effective_tier(spec.tier, untrusted_origin=untrusted)
        action = await ctx.start_action(name, valid, tier, untrusted_origin=untrusted)
        approval_id: str | None = None
        if needs_approval(tier):
            approval = await ctx.create_approval(
                action,
                tier="dangerous" if tier == "dangerous" else "write",
                reason=approval_reason(spec, untrusted_origin=untrusted),
                preview=approval_preview(valid),
                untrusted_origin=untrusted,
            )
            approval_id = approval.id
        if untrusted:
            log.warning("gateway.untrusted_origin", tool=name, tier=tier)
        return PreparedCall(
            name=name,
            args=valid,
            action_id=action.id,
            approval_id=approval_id,
            untrusted_origin=untrusted,
        )

    async def execute(
        self, ctx: RunContext, call: PreparedCall, decision: ApprovalStatus | None = None
    ) -> ToolOutcome:
        """Run a prepared call. ``decision`` is the approval's final status if it needed one."""
        if call.error is not None or call.action_id is None:
            return ToolOutcome(
                ok=False,
                content=f"Error: {call.error}",
                status="failed",
                error=ApiError(code="validation_error", message=call.error or "invalid call"),
            )
        if call.approval_id is not None and decision != "approved":
            status: ActionStatus = "denied" if decision == "denied" else "cancelled"
            await ctx.finish_action(call.action_id, status, summary=f"Approval {decision}")
            return ToolOutcome(
                ok=False,
                content=f"The user did not approve {call.name} (approval {decision}).",
                status=status,
            )
        spec = self.spec(call.name)
        if spec is None:
            error = ApiError(code="unavailable", message=f"Tool {call.name} is no longer available")
            await ctx.finish_action(call.action_id, "failed", error=error)
            return ToolOutcome(
                ok=False, content=f"Error: {error.message}", status="failed", error=error
            )
        ctx.acted = ctx.acted or spec.tier != "read"
        try:
            async with asyncio.timeout(spec.timeout_s + 10):
                result = await self.invoke(call.name, call.args)
        except TimeoutError:
            error = ApiError(code="timeout", message=f"{spec.name} timed out")
        except SantroError as exc:
            error = exc.to_api()
        except Exception as exc:
            log.exception("gateway.tool_crashed", tool=call.name)
            error = ApiError(code="internal", message=f"{spec.name} failed ({type(exc).__name__})")
        else:
            await ctx.finish_action(
                call.action_id, "succeeded", summary=result.summary or result.content
            )
            raw = clip(result.content)
            content = untrusted_block(spec.name, raw) if spec.untrusted_output else raw
            if spec.untrusted_output:
                ctx.untrusted_seen = True
            return ToolOutcome(
                ok=True,
                content=content,
                status="succeeded",
                untrusted=spec.untrusted_output,
                raw=raw,
            )
        await ctx.finish_action(call.action_id, "failed", error=error)
        return ToolOutcome(
            ok=False,
            content=clip(f"Error ({error.code}): {error.message}"),
            status="failed",
            error=error,
        )

    async def run(
        self,
        ctx: RunContext,
        name: str,
        args: dict[str, Any],
        *,
        taint: TaintTracker | None = None,
    ) -> ToolOutcome:
        """prepare → wait for approval if needed → execute (used by the fast path)."""
        call = await self.prepare(ctx, name, args, taint=taint)
        decision: ApprovalStatus | None = None
        if call.approval_id is not None:
            decision = (await ctx.wait_approval(call.approval_id)).status
        return await self.execute(ctx, call, decision)
