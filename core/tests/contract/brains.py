"""Test brains for driving the real core through the contract suite (no LLM involved)."""

from __future__ import annotations

import asyncio

from santro.sessions.runs import RunContext

REPLY = (
    "Here's what I found. Your notes mention it twice, most recently last Tuesday, and nothing "
    "needs your attention right now. I can dig deeper or save a summary to your notes whenever "
    "you like, just say the word and I will take care of it for you."
)


class ScriptedBrain:
    """Mirrors the mock's default script: recall, plan, one read tool, ~45 streamed tokens."""

    def __init__(self, delay_s: float = 0.002) -> None:
        self.delay_s = delay_s

    async def handle(self, ctx: RunContext) -> None:
        ctx.step("recall", "Recalled your profile.")
        ctx.step("plan", "Checking your notes.")
        action = await ctx.start_action("notes.list", {"query": ctx.content[:40]}, "read")
        await asyncio.sleep(self.delay_s)
        await ctx.finish_action(action, "succeeded", summary="Found 2 matching notes")
        words = REPLY.split(" ")
        for i, word in enumerate(words):
            ctx.token(word if i == len(words) - 1 else word + " ")
            await asyncio.sleep(self.delay_s)
        await ctx.finish_reply()
