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
from santro.brain.context import build_messages
from santro.brain.fastpath import FastPath, Intent
from santro.brain.graph import run_agent
from santro.brain.llm import LLMClient, ModelRole, TextDelta
from santro.brain.router import Decision, Router
from santro.memory.facts import FactStore
from santro.memory.manager import MemoryManager
from santro.sessions.manager import SessionManager
from santro.sessions.runs import RunContext
from santro.tools.catalog import ToolCatalog
from santro.tools.gateway import ToolGateway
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
    ) -> None:
        self.llm = llm
        self.tools = tools
        self.catalog = catalog
        self.sessions = sessions
        self.facts = facts
        self.voice = voice
        self.fastpath = fastpath or FastPath()
        self.router = router or Router(llm, self.fastpath)
        self.checkpointer = checkpointer
        self.memory = memory
        self.voices = voices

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
        built = await self._context(ctx, mode)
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
            )
        except SantroError as exc:
            if role != "cloud" or exc.code not in ("unavailable", "timeout"):
                raise
            ctx.step("reflect", f"Cloud model unavailable ({exc.message}); using the local model.")
            await run_agent(
                ctx=ctx,
                llm=self.llm,
                tools=self.tools,
                messages=built,
                role="main",
                checkpointer=self.checkpointer,
            )
        if ctx.reply_text.strip():
            await ctx.finish_reply()
        else:
            await ctx.reply("I don't have an answer for that.")

    # ------------------------------------------------------------------ modes

    async def _context(self, ctx: RunContext, mode: str) -> list[dict[str, Any]]:
        summary: str | None = None
        memories: list[str] = []
        if self.memory is not None:
            working = await self.memory.context(ctx.session_id, ctx.message_id)
            history, summary = working.history, working.summary
            try:
                memories = await self.memory.recall(
                    ctx.content, ctx.settings, session_id=ctx.session_id
                )
            except Exception:
                log.exception("brain.recall_failed")
        else:
            history = await self.sessions.recent_messages(ctx.session_id, 21)
            history = [m for m in history if m.id != ctx.message_id]
        profile = await self.facts.profile_facts()
        ctx.step(
            "recall",
            f"Recalled {len(profile)} profile facts and {len(memories)} memories.",
        )
        built = build_messages(
            settings=ctx.settings,
            mode="agent" if mode == "agent" else "cloud" if mode == "cloud" else "chitchat",
            user_text=ctx.content,
            history=history,
            profile_facts=profile,
            memories=memories,
            voice=ctx.channel == "voice",
            summary=summary,
        )
        return built.messages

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
        if intent.tool is None:
            await ctx.reply(intent.reply, intent=intent.name)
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
            text = intent.formatter(outcome.content) if intent.formatter else intent.reply
        elif outcome.status in ("denied", "cancelled"):
            text = "Okay, I won't."
        else:
            reason = outcome.error.message if outcome.error else "it failed"
            text = f"{intent.failure}: {reason}."
        await ctx.reply(text, intent=intent.name)
