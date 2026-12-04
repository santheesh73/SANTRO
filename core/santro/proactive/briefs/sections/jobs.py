"""``jobs``: postings matching ``[watchers.jobs]`` that are new since the last brief."""

from __future__ import annotations

from santro.proactive.briefs.sections._util import plural, speakable
from santro.proactive.sdk import BriefContext, BriefSection
from santro.proactive.watchers.jobs import new_matches

MAX_LINES = 5


async def build(ctx: BriefContext) -> BriefSection | None:
    settings = ctx.settings.watchers.jobs
    if not settings.enabled or not settings.feeds:
        return None
    jobs = await new_matches(ctx, state_key="since_last_brief")
    if not jobs:
        return BriefSection(
            name="jobs", title="Jobs", lines=["No new matching postings."], speakable=""
        )
    lines = [
        f"{job.title}" + (f" — {job.company}" if job.company else "") for job in jobs[:MAX_LINES]
    ]
    if len(jobs) > MAX_LINES:
        lines.append(f"…and {len(jobs) - MAX_LINES} more")
    spoken = speakable(f"{plural(len(jobs), 'new job')} matched your search.")
    return BriefSection(name="jobs", title="Jobs", lines=lines, speakable=spoken)
