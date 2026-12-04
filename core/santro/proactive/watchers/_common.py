"""Helpers shared by the built-in watchers."""

from __future__ import annotations

from collections.abc import Sequence

from santro.proactive.sdk import WatcherContext
from santro.tools.sdk import ToolError

KNOWN_LIMIT = 500


async def unseen(ctx: WatcherContext, key: str, ids: Sequence[str]) -> list[str]:
    """IDs not seen before under ``key``. The first call only records a baseline (returns []),
    so enabling a watcher doesn't replay the past."""
    known: list[str] | None = await ctx.state.get(key)
    if known is None:
        await ctx.state.set(key, list(ids)[-KNOWN_LIMIT:])
        return []
    seen = set(known)
    fresh = [i for i in ids if i not in seen]
    if fresh:
        await ctx.state.set(key, [*known, *fresh][-KNOWN_LIMIT:])
    return fresh


async def explain_once(ctx: WatcherContext, error: ToolError) -> None:
    """Log a configuration problem (e.g. not connected) once, not every interval."""
    if await ctx.state.get("last_error") != error.message:
        ctx.log.warning("watcher.unavailable", code=error.code, reason=error.message)
        await ctx.state.set("last_error", error.message)
