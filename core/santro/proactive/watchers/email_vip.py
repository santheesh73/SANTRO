"""``email_vip``: new unread Gmail from ``[watchers.email_vip] senders``.

Only the sender, subject and a short snippet reach the notification; bodies are never logged.
"""

from __future__ import annotations

from santro.proactive.sdk import NotificationDraft, Watcher, WatcherContext
from santro.proactive.watchers._common import explain_once, unseen
from santro.tools.integrations.google import Google
from santro.tools.sdk import ToolError

SNIPPET_CHARS = 140


def vip_query(senders: list[str]) -> str:
    who = " OR ".join(f"from:{s}" for s in senders)
    return f"is:unread newer_than:2d ({who})"


class EmailVipWatcher(Watcher):
    name = "email_vip"
    default_interval_s = 300

    async def check(self, ctx: WatcherContext) -> list[NotificationDraft]:
        senders = ctx.settings.watchers.email_vip.senders
        if not senders:
            return []
        try:
            google = Google.from_keyring(ctx.http)
            emails = await google.search_emails(vip_query(senders), limit=20)
        except ToolError as exc:
            await explain_once(ctx, exc)
            return []
        fresh = set(await unseen(ctx, "messages", [e.id for e in reversed(emails)]))
        drafts: list[NotificationDraft] = []
        for email in emails:
            if email.id not in fresh:
                continue
            sender = email.sender.split("<")[0].strip().strip('"') or email.sender
            snippet = email.snippet[:SNIPPET_CHARS]
            drafts.append(
                NotificationDraft(
                    kind="email",
                    title=f"Email from {sender}",
                    body=f"{email.subject}\n{snippet}".strip(),
                    priority="high",
                    link=f"https://mail.google.com/mail/u/0/#inbox/{email.thread_id}",
                    dedupe_key=f"email:{email.id}",
                )
            )
        return drafts
