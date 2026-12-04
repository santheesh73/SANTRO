"""``email``: unread mail from the last day, VIP senders (``[watchers.email_vip] senders``)
first."""

from __future__ import annotations

from santro.proactive.briefs.sections._util import plural, safe_call, speakable
from santro.proactive.sdk import BriefContext, BriefSection

QUERY = "in:inbox is:unread newer_than:1d"
MAX_LINES = 5


async def build(ctx: BriefContext) -> BriefSection | None:
    emails = await safe_call(ctx, "google.search_email", query=QUERY, limit=25)
    if not isinstance(emails, list):
        return None
    if not emails:
        return BriefSection(
            name="email", title="Email", lines=["No new unread email."], speakable=""
        )
    vips = [v.lower() for v in ctx.settings.watchers.email_vip.senders]

    def is_vip(sender: str) -> bool:
        return any(v in sender.lower() for v in vips)

    ordered = sorted(emails, key=lambda e: not is_vip(str(e.get("sender", ""))))
    lines = [
        ("★ " if is_vip(str(e.get("sender", ""))) else "")
        + f"{_name(str(e.get('sender', '')))}: {e.get('subject') or '(no subject)'}"
        for e in ordered[:MAX_LINES]
    ]
    if len(emails) > MAX_LINES:
        lines.append(f"…and {len(emails) - MAX_LINES} more")
    vip_count = sum(1 for e in emails if is_vip(str(e.get("sender", ""))))
    from_vips = f", {vip_count} from people you follow" if vip_count else ""
    spoken = speakable(f"You have {plural(len(emails), 'unread email')}{from_vips}.")
    return BriefSection(name="email", title="Email", lines=lines, speakable=spoken)


def _name(sender: str) -> str:
    """ "Anna Rao <anna@x.com>" → "Anna Rao"."""
    name = sender.split("<")[0].strip().strip('"')
    return name or sender
