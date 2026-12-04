"""``focus``: one suggestion for the day, from your todos and calendar (no model needed).

It picks the most urgent todo (overdue, then due, then the oldest) and the longest free stretch
between your timed events, and suggests doing one in the other.
"""

from __future__ import annotations

from datetime import datetime, time, timedelta

from santro.proactive.briefs.sections._util import clock, safe_call, speakable, target_day
from santro.proactive.briefs.sections.todos import due_soon, open_todos
from santro.proactive.sdk import BriefContext, BriefSection

DAY_START = time(9, 0)
DAY_END = time(18, 0)
MIN_BLOCK = timedelta(minutes=45)


def _parse(value: object, ctx: BriefContext) -> datetime | None:
    if not isinstance(value, str) or "T" not in value:
        return None
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if moment.tzinfo is not None and ctx.now.tzinfo is not None:
        return moment.astimezone(ctx.now.tzinfo)
    return moment


def free_block(
    events: list[dict[str, object]], ctx: BriefContext
) -> tuple[datetime, datetime] | None:
    """The longest gap of 45+ minutes between 09:00 and 18:00 on the brief's day."""
    day = target_day(ctx)
    zone = ctx.now.tzinfo
    start = datetime.combine(day, DAY_START, zone)
    end = datetime.combine(day, DAY_END, zone)
    if ctx.kind == "morning" and ctx.now > start:
        start = ctx.now.replace(second=0, microsecond=0)
    busy = sorted(
        (s, e)
        for event in events
        if not event.get("all_day")
        and (s := _parse(event.get("start"), ctx)) is not None
        and (e := _parse(event.get("end"), ctx)) is not None
    )
    best: tuple[datetime, datetime] | None = None
    cursor = start
    for busy_start, busy_end in [*busy, (end, end)]:
        gap_end = min(busy_start, end)
        if gap_end - cursor >= MIN_BLOCK and (best is None or gap_end - cursor > best[1] - best[0]):
            best = (cursor, gap_end)
        cursor = max(cursor, busy_end)
    return best


async def build(ctx: BriefContext) -> BriefSection | None:
    todos = await open_todos(ctx)
    if not todos:
        return None
    urgent = due_soon(todos, ctx)
    task = str((urgent or todos)[0].get("text"))
    events = await safe_call(
        ctx, "google.list_events", start=target_day(ctx).isoformat(), days=1, limit=20
    )
    block = free_block(events, ctx) if isinstance(events, list) else None
    if block:
        when = f"{block[0]:%H:%M}–{block[1]:%H:%M}"
        line = f"Do “{task}” in your free block, {when}."
        spoken = speakable(f"Suggested focus: {task}, from {clock(block[0].isoformat(), ctx)}.")
    else:
        line = f"Start with “{task}”."
        spoken = speakable(f"Suggested focus: {task}.")
    return BriefSection(name="focus", title="Focus", lines=[line], speakable=spoken)
