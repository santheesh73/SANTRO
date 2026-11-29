"""``greeting``: the date and day. When it's listed, it replaces the brief's built-in opening."""

from __future__ import annotations

from santro.proactive.briefs.sections._util import speakable
from santro.proactive.sdk import BriefContext, BriefSection


async def build(ctx: BriefContext) -> BriefSection:
    name = ctx.settings.user.name
    now = ctx.now
    date_text = f"{now:%A}, {now.day} {now:%B %Y}"
    if ctx.kind == "morning":
        hello = f"Good morning, {name}."
        spoken = speakable(hello, f"It's {now:%A}, {now.day} {now:%B}.")
    else:
        hello = f"Good evening, {name}."
        spoken = speakable(hello, "Here's your evening wrap-up.")
    return BriefSection(name="greeting", title=hello, lines=[date_text], speakable=spoken)
