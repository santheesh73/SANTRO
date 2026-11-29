"""``calendar``: today's (evening: tomorrow's) events from Google Calendar."""

from __future__ import annotations

from santro.proactive.briefs.sections._util import (
    clock,
    day_word,
    plural,
    safe_call,
    speakable,
    target_day,
)
from santro.proactive.sdk import BriefContext, BriefSection

MAX_LINES = 8


async def build(ctx: BriefContext) -> BriefSection | None:
    events = await safe_call(
        ctx, "google.list_events", start=target_day(ctx).isoformat(), days=1, limit=20
    )
    if not isinstance(events, list):
        return None
    when = day_word(ctx)
    title = "Today" if ctx.kind == "morning" else "Tomorrow"
    if not events:
        return BriefSection(
            name="calendar",
            title=title,
            lines=[f"Nothing on your calendar {when}."],
            speakable=f"Your calendar is free {when}.",
        )
    lines: list[str] = []
    for event in events[:MAX_LINES]:
        at = "All day" if event.get("all_day") else clock(str(event.get("start", "")), ctx)
        place = f" ({event['location']})" if event.get("location") else ""
        lines.append(f"{at} {event.get('title') or 'Untitled'}{place}".strip())
    if len(events) > MAX_LINES:
        lines.append(f"…and {len(events) - MAX_LINES} more")
    timed = [e for e in events if not e.get("all_day")]
    first = timed[0] if timed else events[0]
    first_at = clock(str(first.get("start", "")), ctx)
    spoken = speakable(
        f"You have {plural(len(events), 'event')} {when}.",
        f"First is {first.get('title') or 'an event'}" + (f" at {first_at}." if first_at else "."),
    )
    return BriefSection(name="calendar", title=title, lines=lines, speakable=spoken)
