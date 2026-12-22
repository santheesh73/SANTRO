"""Runs: one user turn handled end to end.

The :class:`RunManager` owns the contract §5 ordering guarantee for every run, whatever the brain
does::

    run.started → (agent.step | tool.* | approval.* | assistant.token)*
                → assistant.done? → run.finished

* ``run.finished`` is emitted exactly once (``try/finally``).
* If reply tokens were streamed but the brain didn't finish the reply (failure, cancel), the
  partial reply is persisted and ``assistant.done`` is sent with ``meta.interrupted = true``.
* When a run ends, its still-running actions are cancelled and its pending approvals expire.

The brain plugs in through the :class:`Brain` protocol and talks to the run only through
:class:`RunContext`.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Literal, Protocol

import structlog
from pydantic import JsonValue

from santro.api.errors import SantroError, not_found
from santro.api.schemas import (
    Action,
    ApiError,
    Approval,
    Channel,
    Message,
    MessageMeta,
    Route,
    Settings,
    Tier,
    new_id,
    utcnow,
)
from santro.api.schemas.models import ActionStatus, ApprovalTier
from santro.bus import EventBus
from santro.bus.events import (
    AgentStepData,
    AgentStepEvent,
    AssistantDoneData,
    AssistantDoneEvent,
    AssistantTokenData,
    AssistantTokenEvent,
    RunFinishedData,
    RunFinishedEvent,
    RunStartedData,
    RunStartedEvent,
    RunStatus,
    StepKind,
)
from santro.observability import bind_run, unbind_run
from santro.sessions.manager import SessionManager
from santro.storage import Database
from santro.storage.models import RunRow
from santro.tools.actions import ActionLog
from santro.tools.approvals import ApprovalService

log = structlog.get_logger(__name__)

KILL_GRACE_S = 0.35
"""How long ``/kill`` waits for cancelled runs to emit ``run.finished`` (budget: 500 ms total)."""


class Brain(Protocol):
    """Anything that can handle a run: the agent (P2), the brief runner (P9), test scripts.

    A brain may also define ``async def route(self, ctx) -> Route``; it is awaited before
    ``run.started`` is published so the event carries the real route.
    """

    async def handle(self, ctx: RunContext) -> None: ...


class UnavailableBrain:
    """Extension point used until the P2 brain is wired in: fails runs with ``unavailable``."""

    def __init__(self, message: str) -> None:
        self.message = message

    async def handle(self, ctx: RunContext) -> None:
        raise SantroError("unavailable", self.message)


@dataclass(eq=False)
class RunContext:
    """What a brain may do inside a run. Every method emits the matching contract event."""

    run_id: str
    session_id: str
    message_id: str
    content: str
    channel: Channel
    route: Route
    settings: Settings
    _manager: RunManager
    route_override: Route | None = None
    """The client's forced ``mode`` (``None`` = automatic)."""
    scratch: dict[str, object] = field(default_factory=dict)
    """Per-run state a brain can keep between ``route()`` and ``handle()``."""
    untrusted_seen: bool = False
    """Set by the Tool Gateway once a tool returned outside content (a web page, an email…):
    the reply may then repeat text Santro must not learn from (see the memory writer)."""
    acted: bool = False
    """Set by the Tool Gateway once a tool that changes something was called: from then on the
    run must not start over."""
    _reply_id: str | None = None
    _reply: list[str] = field(default_factory=list)
    _done: Message | None = None

    # -- progress -------------------------------------------------------------------

    def step(self, kind: StepKind, text: str) -> None:
        self._manager.bus.publish(
            AgentStepEvent(
                session_id=self.session_id,
                data=AgentStepData(run_id=self.run_id, step_id=new_id("stp"), kind=kind, text=text),
            )
        )

    # -- reply ----------------------------------------------------------------------

    @property
    def reply_text(self) -> str:
        return "".join(self._reply)

    @property
    def replied(self) -> bool:
        return self._done is not None

    def token(self, delta: str) -> None:
        if self._done is not None:
            raise RuntimeError("reply already finished")
        if not delta:
            return
        if self._reply_id is None:
            self._reply_id = new_id("msg")
        self._reply.append(delta)
        self._manager.bus.publish(
            AssistantTokenEvent(
                session_id=self.session_id,
                data=AssistantTokenData(run_id=self.run_id, message_id=self._reply_id, delta=delta),
            )
        )

    async def finish_reply(self, **meta: JsonValue) -> Message:
        """Persist the streamed reply and emit ``assistant.done`` (idempotent)."""
        if self._done is not None:
            return self._done
        # assistant.done must be the last run-body event: settle leftovers first.
        await self._manager.settle(self.run_id, reason="Reply finished")
        message = await self._manager.sessions.add_message(
            self.session_id,
            role="assistant",
            content=self.reply_text,
            run_id=self.run_id,
            message_id=self._reply_id or new_id("msg"),
            meta=MessageMeta.model_validate(
                {
                    "route": self.route,
                    "model": self.settings.models.main,
                    "channel": self.channel,
                    "mode": self.settings.modes.active,
                    **meta,
                }
            ),
        )
        self._done = message
        self._manager.bus.publish(
            AssistantDoneEvent(
                session_id=self.session_id,
                data=AssistantDoneData(run_id=self.run_id, message=message),
            )
        )
        return message

    async def reply(self, text: str, **meta: JsonValue) -> Message:
        """Convenience for non-streaming replies: one token, then done."""
        self.token(text)
        return await self.finish_reply(**meta)

    # -- actions & approvals --------------------------------------------------------

    async def start_action(
        self,
        tool: str,
        args: dict[str, JsonValue],
        tier: Tier,
        *,
        untrusted_origin: bool = False,
    ) -> Action:
        return await self._manager.actions.start(
            tool=tool,
            args=args,
            tier=tier,
            run_id=self.run_id,
            session_id=self.session_id,
            untrusted_origin=untrusted_origin,
        )

    async def finish_action(
        self,
        action: Action | str,
        status: ActionStatus,
        *,
        summary: str | None = None,
        error: ApiError | None = None,
    ) -> Action:
        action_id = action if isinstance(action, str) else action.id
        return await self._manager.actions.finish(action_id, status, summary=summary, error=error)

    async def request_approval(
        self,
        action: Action,
        *,
        tier: ApprovalTier,
        reason: str,
        preview: str | None = None,
        untrusted_origin: bool = False,
    ) -> Approval:
        """Create an approval and wait for its resolution (approved / denied / expired)."""
        approval = await self.create_approval(
            action, tier=tier, reason=reason, preview=preview, untrusted_origin=untrusted_origin
        )
        return await self.wait_approval(approval)

    async def create_approval(
        self,
        action: Action,
        *,
        tier: ApprovalTier,
        reason: str,
        preview: str | None = None,
        untrusted_origin: bool = False,
    ) -> Approval:
        """Create a pending approval without waiting (for graph interrupts)."""
        return await self._manager.approvals.request(
            action=action,
            tier=tier,
            reason=reason,
            preview=preview,
            untrusted_origin=untrusted_origin,
        )

    async def wait_approval(self, approval: Approval | str) -> Approval:
        if isinstance(approval, str):
            approval = await self._manager.approvals.get(approval)
        return await self._manager.approvals.wait(approval)


@dataclass(eq=False)
class ActiveRun:
    id: str
    session_id: str
    task: asyncio.Task[None]
    started: float


RunFinishedHook = Callable[[RunContext, RunStatus], Awaitable[None]]


def _why(error: ApiError | None) -> dict[str, JsonValue]:
    """What to log about a failure: its code and reason, never the message (it can quote you)."""
    if error is None:
        return {}
    why: dict[str, JsonValue] = {"error": error.code}
    if isinstance(error.details, dict) and "reason" in error.details:
        why["reason"] = error.details["reason"]
    return why


class RunManager:
    def __init__(
        self,
        *,
        db: Database,
        bus: EventBus,
        sessions: SessionManager,
        actions: ActionLog,
        approvals: ApprovalService,
        settings: Callable[[], Settings],
        brain: Brain,
    ) -> None:
        self.db = db
        self.bus = bus
        self.sessions = sessions
        self.actions = actions
        self.approvals = approvals
        self._settings = settings
        self.brain = brain
        self._active: dict[str, ActiveRun] = {}
        self._finished_hooks: list[RunFinishedHook] = []

    def on_finished(self, hook: RunFinishedHook) -> None:
        """Register a background hook (e.g. the memory writer, auto-titles) run after each run."""
        self._finished_hooks.append(hook)

    @property
    def active_count(self) -> int:
        return len(self._active)

    async def submit(
        self,
        session_id: str,
        content: str,
        *,
        role: Literal["user", "system"] = "user",
        channel: Channel | None = None,
        route: Route | None = None,
        brain: Brain | None = None,
    ) -> tuple[Message, str]:
        """Persist the input message, create the run and start it in the background."""
        session = await self.sessions.get(session_id)
        channel = channel or session.channel
        run_id = new_id("run")
        message = await self.sessions.add_message(
            session_id,
            role=role,
            content=content,
            run_id=run_id,
            meta=MessageMeta(channel=channel),
        )
        provisional: Route = route or "agent"
        async with self.db.session() as s:
            s.add(
                RunRow(
                    id=run_id,
                    session_id=session_id,
                    message_id=message.id,
                    route=provisional,
                    channel=channel,
                    status="running",
                )
            )
        ctx = RunContext(
            run_id=run_id,
            session_id=session_id,
            message_id=message.id,
            content=content,
            channel=channel,
            route=provisional,
            settings=self._settings(),
            _manager=self,
            route_override=route,
        )
        task = asyncio.create_task(self._play(ctx, brain or self.brain), name=f"run:{run_id}")
        self._active[run_id] = ActiveRun(run_id, session_id, task, time.monotonic())
        return message, run_id

    async def _play(self, ctx: RunContext, brain: Brain) -> None:
        bind_run(run_id=ctx.run_id, session_id=ctx.session_id)
        started = self._active[ctx.run_id].started if ctx.run_id in self._active else None
        t0 = started or time.monotonic()
        status: RunStatus = "succeeded"
        error: ApiError | None = None
        try:
            await self._route(ctx, brain)
            await brain.handle(ctx)
            if ctx._reply and not ctx.replied:
                await ctx.finish_reply()
        except asyncio.CancelledError:
            status, error = "cancelled", ApiError(code="cancelled", message="Run cancelled")
        except SantroError as exc:
            status, error = "failed", exc.to_api()
        except Exception:
            log.exception("run.crashed")
            status, error = "failed", ApiError(code="internal", message="The run failed")
        finally:
            await self._finalize(ctx, status, error, t0)
            unbind_run()

    async def _route(self, ctx: RunContext, brain: Brain) -> None:
        """Let the brain pick the route (fast path / router), then publish ``run.started``.

        Nothing else can be emitted for a run before this: every run event comes from the
        run's own task.
        """
        route_fn = getattr(brain, "route", None)
        if route_fn is not None:
            try:
                ctx.route = await route_fn(ctx)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("run.route_failed")
                ctx.route = ctx.route_override or "agent"
        self._publish_started(ctx)

    def _publish_started(self, ctx: RunContext) -> None:
        if ctx.scratch.get("_started"):
            return
        ctx.scratch["_started"] = True
        self.bus.publish(
            RunStartedEvent(
                session_id=ctx.session_id,
                data=RunStartedData(
                    run_id=ctx.run_id,
                    message_id=ctx.message_id,
                    route=ctx.route,
                    channel=ctx.channel,
                ),
            )
        )

    async def _finalize(
        self, ctx: RunContext, status: RunStatus, error: ApiError | None, t0: float
    ) -> None:
        self._publish_started(ctx)  # e.g. cancelled while routing

        # Shielded so a second cancel (e.g. kill during cancel) can't skip run.finished.
        async def cleanup() -> None:
            await self.settle(ctx.run_id, reason=f"Run {status}")
            if ctx._reply and not ctx.replied:
                try:
                    await ctx.finish_reply(interrupted=True)
                except Exception:
                    log.exception("run.partial_reply_failed")

        try:
            await asyncio.shield(cleanup())
        except asyncio.CancelledError:
            pass
        except Exception:
            log.exception("run.cleanup_failed")

        duration_ms = round((time.monotonic() - t0) * 1000)
        try:
            await asyncio.shield(
                self._persist_finish(ctx.run_id, ctx.route, status, error, duration_ms)
            )
        except Exception:
            log.exception("run.persist_failed")
        self._active.pop(ctx.run_id, None)
        self.bus.publish(
            RunFinishedEvent(
                session_id=ctx.session_id,
                data=RunFinishedData(
                    run_id=ctx.run_id, status=status, duration_ms=duration_ms, error=error
                ),
            )
        )
        log.info("run.finished", status=status, duration_ms=duration_ms, **_why(error))
        for hook in self._finished_hooks:
            asyncio.create_task(self._run_hook(hook, ctx, status))  # noqa: RUF006 - fire&forget

    async def _run_hook(self, hook: RunFinishedHook, ctx: RunContext, status: RunStatus) -> None:
        try:
            await hook(ctx, status)
        except Exception:
            log.exception("run.hook_failed", hook=getattr(hook, "__name__", repr(hook)))

    async def _persist_finish(
        self,
        run_id: str,
        route: Route,
        status: RunStatus,
        error: ApiError | None,
        duration_ms: int,
    ) -> None:
        async with self.db.session() as s:
            row = await s.get(RunRow, run_id)
            if row is None:
                return
            row.status = status
            row.route = route
            row.finished_at = utcnow()
            row.duration_ms = duration_ms
            row.error = error.model_dump(mode="json") if error else None
            s.add(row)

    async def settle(self, run_id: str, *, reason: str) -> None:
        """Cancel the run's still-running actions and expire its pending approvals."""
        await self.actions.cancel_running(run_id=run_id, reason=reason)
        await self.approvals.expire_for_run(run_id)

    # ------------------------------------------------------------------ control

    async def cancel(self, run_id: str) -> None:
        active = self._active.get(run_id)
        if active is None:
            async with self.db.session() as s:
                row = await s.get(RunRow, run_id)
            if row is None:
                raise not_found("Run", run_id)
            raise SantroError("conflict", f"Run has already {row.status}")
        active.task.cancel()

    async def cancel_session(self, session_id: str) -> None:
        tasks = [a.task for a in self._active.values() if a.session_id == session_id]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.wait(tasks, timeout=KILL_GRACE_S)

    async def kill(self) -> tuple[int, int]:
        """Cancel every run. Returns ``(cancelled_runs, cancelled_actions)``."""
        tasks = [a.task for a in self._active.values()]
        for task in tasks:
            task.cancel()
        cancelled_actions = await self.actions.cancel_running(reason="Stopped by kill switch")
        if tasks:
            await asyncio.wait(tasks, timeout=KILL_GRACE_S)
        return len(tasks), cancelled_actions

    async def recover(self) -> None:
        """After a restart: runs and actions left ``running`` are marked cancelled."""
        from sqlmodel import select

        async with self.db.session() as s:
            rows = list((await s.exec(select(RunRow).where(RunRow.status == "running"))).all())
            for row in rows:
                row.status = "cancelled"
                row.finished_at = utcnow()
                row.error = {"code": "cancelled", "message": "Core restarted"}
                s.add(row)
        await self.actions.cancel_running(reason="Core restarted")
        if rows:
            log.warning("runs.recovered", count=len(rows))

    async def shutdown(self) -> None:
        tasks = [a.task for a in self._active.values()]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.wait(tasks, timeout=2)
