"""``calendar``: a heads-up ``[watchers.calendar] lead_minutes`` before each timed event."""

from __future__ import annotations

from datetime import datetime, timedelta

from santro.proactive.notify import local_now
from santro.proactive.sdk import NotificationDraft, Watcher, WatcherContext
from santro.proactive.watchers._common import explain_once
from santro.tools.integrations.google import Google
from santro.tools.sdk import ToolError


class CalendarWatcher(Watcher):
    name = "calendar"
    default_interval_s = 60

    async def check(self, ctx: WatcherContext) -> list[NotificationDraft]:
        lead = timedelta(minutes=ctx.settings.watchers.calendar.lead_minutes)
        now = local_now(ctx.settings)
        try:
            google = Google.from_keyring(ctx.http)
            events = await google.list_events(now - timedelta(minutes=1), now + lead, limit=20)
        except ToolError as exc:
            await explain_once(ctx, exc)
            return []
        drafts: list[NotificationDraft] = []
        for event in events:
            if event.all_day:
                continue
            start = datetime.fromisoformat(event.start)
            minutes = max(0, round((start - now).total_seconds() / 60))
            when = "now" if minutes == 0 else f"in {minutes} min"
            where = f" at {event.location}" if event.location else ""
            drafts.append(
                NotificationDraft(
                    kind="calendar",
                    title=f"{event.title} {when}",
                    body=f"Starts {start.astimezone(now.tzinfo):%H:%M}{where}.",
                    priority="high",
                    link=event.url,
                    dedupe_key=f"calendar:{event.id}:{event.start}",
                )
            )
        return drafts
