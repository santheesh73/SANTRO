"""``SantroBrain``: the production :class:`~santro.sessions.runs.Brain`.

``route()`` (before ``run.started``): fast path → router → ``Decision``.
``handle()``: fast intent | chitchat (one streamed reply, no tools) | agent / cloud (LangGraph).
"""

from __future__ import annotations

from typing import Any

import structlog
from langgraph.checkpoint.base import BaseCheckpointSaver

from santro.api.errors import SantroError
from santro.api.schemas import Route
from santro.brain.context import (
    PROMPT_LIMIT,
    TOOL_BUDGET,
    build_messages,
    fit_messages,
    tools_tokens,
)
from santro.brain.fastpath import FastPath, Intent
from santro.brain.graph import run_agent
from santro.brain.llm import LLMClient, ModelRole, TextDelta
from santro.brain.router import Decision, Router
from santro.brain.toolselect import select_tools
from santro.memory.facts import FactStore
from santro.memory.manager import MemoryManager
from santro.modes import ModeManager
from santro.modes.wording import line
from santro.sessions.manager import SessionManager
from santro.sessions.runs import RunContext
from santro.tools.catalog import ToolCatalog
from santro.tools.gateway import ToolGateway
from santro.tools.trust import TaintTracker, untrusted_block
from santro.tools.types import ToolSpec
from santro.voice_bridge.client import VoiceBridge
from santro.voice_bridge.voices import VoiceSwitcher

log = structlog.get_logger(__name__)

DECISION_KEY = "decision"


class SantroBrain:
    def __init__(
        self,
        *,
        llm: LLMClient,
        tools: ToolGateway,
        catalog: ToolCatalog,
        sessions: SessionManager,
        facts: FactStore,
        voice: VoiceBridge,
        router: Router | None = None,
        fastpath: FastPath | None = None,
        checkpointer: BaseCheckpointSaver[Any] | None = None,
        memory: MemoryManager | None = None,
        voices: VoiceSwitcher | None = None,
        modes: ModeManager | None = None,
    ) -> None:
        self.llm = llm
        self.tools = tools
        self.catalog = catalog
        self.sessions = sessions
        self.facts = facts
        self.voice = voice
        self.fastpath = fastpath or FastPath(modes.registry.ids if modes is not None else None)
        self.router = router or Router(llm, self.fastpath)
        self.checkpointer = checkpointer
        self.memory = memory
        self.voices = voices
        self.modes = modes

    # ------------------------------------------------------------------ route

    async def route(self, ctx: RunContext) -> Route:
        decision = await self.router.decide(
            ctx.content, ctx.settings, override=ctx.route_override, run_id=ctx.run_id
        )
        ctx.scratch[DECISION_KEY] = decision
        log.info("brain.routed", mode=decision.mode, route=decision.route, reason=decision.reason)
        return decision.route

    # ------------------------------------------------------------------ handle

    async def handle(self, ctx: RunContext) -> None:
        decision = ctx.scratch.get(DECISION_KEY)
        if not isinstance(decision, Decision):
            ctx.route = await self.route(ctx)
            decision = ctx.scratch[DECISION_KEY]
            assert isinstance(decision, Decision)
        if decision.mode == "fast" and decision.intent is not None:
            await self._fast(ctx, decision.intent)
            return
        mode = decision.mode if decision.mode != "fast" else "chitchat"
        built, offered, taint = await self._context(ctx, mode)
        if mode == "chitchat":
            await self._chitchat(ctx, built)
            return
        role: ModelRole = "cloud" if mode == "cloud" else "main"
        try:
            await run_agent(
                ctx=ctx,
                llm=self.llm,
                tools=self.tools,
                messages=built,
                role=role,
                checkpointer=self.checkpointer,
                offered=None if role == "cloud" else offered,
                taint=taint,
            )
        except SantroError as exc:
            if role != "cloud" or exc.code not in ("unavailable", "timeout"):
                raise
            if ctx.acted:  # starting over could send the same email twice
                raise SantroError(
                    exc.code,
                    f"The cloud model stopped partway ({exc.message}). What Santro did before "
                    "that is under Activity.",
                    details=exc.details,
                ) from exc
            ctx.step("reflect", f"Cloud model unavailable ({exc.message}); using the local model.")
            await run_agent(
                ctx=ctx,
                llm=self.llm,
                tools=self.tools,
                messages=built,
                role="main",
                checkpointer=self.checkpointer,
                offered=offered,
                taint=taint,
            )
        if ctx.reply_text.strip():
            await ctx.finish_reply()
        else:
            await ctx.reply("I don't have an answer for that.")

    # ------------------------------------------------------------------ modes

    async def _context(
        self, ctx: RunContext, mode: str
    ) -> tuple[list[dict[str, Any]], list[ToolSpec], TaintTracker]:
        """The first call's messages, the tools a local model is offered with them, and the
        outside text (indexed files) that recall already put in the prompt."""
        summary: str | None = None
        memories: list[str] = []
        taint = TaintTracker()
        if self.memory is not None:
            working = await self.memory.context(ctx.session_id, ctx.message_id)
            history, summary = working.history, working.summary
            try:
                recalled = await self.memory.recall(
                    ctx.content, ctx.settings, session_id=ctx.session_id
                )
            except Exception:
                log.exception("brain.recall_failed")
                recalled = []
            for memory in recalled:
                if memory.outside:
                    taint.add("memory", memory.text)
                    memories.append(untrusted_block("indexed_file", memory.text))
                else:
                    memories.append(memory.text)
            ctx.untrusted_seen = ctx.untrusted_seen or taint.tainted
        else:
            history = await self.sessions.recent_messages(ctx.session_id, 21)
            history = [m for m in history if m.id != ctx.message_id]
        profile = await self.facts.profile_facts()
        ctx.step(
            "recall",
            f"Recalled {len(profile)} profile facts and {len(memories)} memories.",
        )
        offered: list[ToolSpec] = []
        if mode != "chitchat":
            offered = select_tools(
                ctx.content,
                self.tools.enabled_specs(),
                budget_tokens=TOOL_BUDGET,
                recent=[m.content for m in history[-4:]],
            )
        tool_tokens = 0 if mode == "cloud" else tools_tokens([s.to_openai() for s in offered])
        built = build_messages(
            settings=ctx.settings,
            mode="agent" if mode == "agent" else "cloud" if mode == "cloud" else "chitchat",
            user_text=ctx.content,
            history=history,
            profile_facts=profile,
            memories=memories,
            voice=ctx.channel == "voice",
            summary=summary,
            style=self._style(ctx),
            tool_tokens=tool_tokens,
        )
        messages = built.messages
        if mode != "cloud":
            messages = fit_messages(messages, PROMPT_LIMIT - tool_tokens)
            if messages[-1]["content"] != ctx.content:
                log.warning("brain.message_shortened", chars=len(ctx.content))
                ctx.step(
                    "recall",
                    "Your message is longer than the local model can read at once, "
                    "so I'm using its start and its end.",
                )
        return messages, offered, taint

    def _style(self, ctx: RunContext) -> str | None:
        """The run's mode overlay, from the settings snapshot taken at ``run.started``."""
        if self.modes is None:
            return None
        snapshot = self.modes.snapshot(ctx.settings.modes.active)
        return snapshot.overlay if snapshot.id != "normal" else None

    def _mode_id(self, ctx: RunContext) -> str:
        if self.modes is None:
            return "normal"
        return self.modes.mode(ctx.settings.modes.active).id

    async def _mode_command(self, ctx: RunContext, intent: Intent) -> str:
        if self.modes is None:
            return "I can't change modes here."
        if intent.internal == "mode_query":
            active = self.modes.mode()
            return f"I'm in {active.name} mode: {active.tagline[:1].lower()}{active.tagline[1:]}"
        wanted = intent.args.get("mode")
        ids = [
            i
            for i in self.modes.registry.ids()
            if self.modes.registry.available(self.modes.mode(i), self.modes.settings)
        ]
        if wanted is None:  # "next mode": cycle in display order
            current = self.modes.active_id
            wanted = ids[(ids.index(current) + 1) % len(ids)] if current in ids else ids[0]
        mode = self.modes.registry.get(str(wanted))
        if mode is None:
            names = ", ".join(self.modes.mode(i).name for i in ids[:-1])
            return (
                f"I don't have a {wanted} mode. I have {names} and {self.modes.mode(ids[-1]).name}."
            )
        if mode.id == self.modes.active_id:
            return f"I'm already in {mode.name} mode."
        try:
            await self.modes.switch(mode.id, source=ctx.channel)
        except SantroError as exc:
            return f"I can't switch to {mode.name} mode: {exc.message}"
        return self.modes.confirmation(mode.id)

    async def _chitchat(self, ctx: RunContext, messages: list[dict[str, Any]]) -> None:
        async for event in self.llm.stream(
            messages, role="main", run_id=ctx.run_id, session_id=ctx.session_id
        ):
            if isinstance(event, TextDelta):
                ctx.token(event.text)
        if ctx.reply_text.strip():
            await ctx.finish_reply()
        else:
            await ctx.reply("…")

    async def _fast(self, ctx: RunContext, intent: Intent) -> None:
        if intent.internal == "stop_speaking":
            await self.voice.stop_activity()
            await ctx.reply(intent.reply or "Okay.", intent=intent.name)
            return
        if intent.internal == "voice_mute":
            try:
                await self.voice.mute()
            except SantroError as exc:
                await ctx.reply(f"I can't mute the microphone: {exc.message}", intent=intent.name)
                return
            await ctx.reply(intent.reply, intent=intent.name)
            return
        if intent.internal == "voice_gender":
            if self.voices is None:
                await ctx.reply("I can't change my voice here.", intent=intent.name)
                return
            await ctx.reply(await self.voices.switch(intent.args["gender"]), intent=intent.name)
            return
        if intent.internal in ("mode_switch", "mode_query"):
            await ctx.reply(await self._mode_command(ctx, intent), intent=intent.name)
            return
        if intent.tool is None:
            await ctx.reply(self._worded(ctx, intent, intent.reply), intent=intent.name)
            return
        if not self.tools.available(intent.tool):
            server = intent.tool.split(".", 1)[0]
            await ctx.reply(
                f"{intent.failure} — the {server} tools aren't installed yet.",
                intent=intent.name,
            )
            return
        outcome = await self.tools.run(ctx, intent.tool, intent.args)
        if outcome.ok:
            text = (
                intent.formatter(outcome.content)
                if intent.formatter
                else self._worded(ctx, intent, intent.reply)
            )
        elif outcome.status in ("denied", "cancelled"):
            text = "Okay, I won't."
        else:
            reason = outcome.error.message if outcome.error else "it failed"
            text = f"{intent.failure}: {reason}."
        await ctx.reply(text, intent=intent.name)

    def _worded(self, ctx: RunContext, intent: Intent, text: str) -> str:
        """A fixed success reply in the run's mode wording (errors stay plain)."""
        return line(self._mode_id(ctx), intent.name, text, **intent.vars)
