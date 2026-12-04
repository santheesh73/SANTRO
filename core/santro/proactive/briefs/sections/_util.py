"""Helpers for brief sections."""

from __future__ import annotations

import re
from datetime import date, datetime
from typing import Any

from santro.proactive.sdk import BriefContext

MAX_SENTENCES = 3
_SENTENCE = re.compile(r"(?<=[.!?])\s+")


async def safe_call(ctx: BriefContext, tool: str, **args: Any) -> Any | None:
    """A read tool's result, or ``None`` if it's not installed, not connected or failing."""
    try:
        return await ctx.call_tool(tool, **args)
    except Exception as exc:  # unavailable source → skip the section
        ctx.log.info("brief.source_unavailable", tool=tool, error=type(exc).__name__)
        return None


def speakable(*sentences: str) -> str:
    """At most three short sentences for text-to-speech."""
    parts: list[str] = []
    for sentence in sentences:
        parts.extend(p.strip() for p in _SENTENCE.split(sentence) if p.strip())
    return " ".join(parts[:MAX_SENTENCES])


def target_day(ctx: BriefContext) -> date:
    """Morning briefs are about today, evening briefs about tomorrow."""
    today = ctx.now.date()
    return today if ctx.kind == "morning" else date.fromordinal(today.toordinal() + 1)


def day_word(ctx: BriefContext) -> str:
    return "today" if ctx.kind == "morning" else "tomorrow"


def clock(value: str, ctx: BriefContext) -> str:
    """ "14:30" from an ISO date-time (in the user's time zone), or "" for all-day/unknown."""
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return ""
    if moment.tzinfo is not None and ctx.now.tzinfo is not None:
        moment = moment.astimezone(ctx.now.tzinfo)
    return moment.strftime("%H:%M")


def plural(count: int, word: str) -> str:
    return f"{count} {word}" + ("" if count == 1 else "s")
