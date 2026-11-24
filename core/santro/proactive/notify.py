"""Notification delivery policy: priority × quiet hours × channel routing.

* **high**: app + spoken (even in quiet hours) + Telegram.
* **normal**: app; spoken only for briefs, never in quiet hours, at most once per 10 minutes;
  Telegram only when you're away (no app open) and not in quiet hours.
* **low**: app only.

"Spoken" needs the voice process running; "Telegram" needs ``[telegram] enabled`` and a chat id.
Delivery to Telegram is done by the bot (it follows ``notification`` events whose
``delivered_via`` includes ``telegram``). Dedupe is by ``dedupe_key`` (the store drops repeats).
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

import structlog

from santro.api.schemas import Channel, Notification, Settings, utcnow
from santro.proactive.notifications import NotificationStore
from santro.proactive.sdk import NotificationDraft
from santro.voice_bridge.client import VoiceBridge

log = structlog.get_logger(__name__)

SPEECH_RATE_LIMIT = timedelta(minutes=10)


class Presence:
    """Is the user at the app? Counted from open app WebSocket connections."""

    def __init__(self) -> None:
        self.app_clients = 0

    def connected(self) -> None:
        self.app_clients += 1

    def disconnected(self) -> None:
        self.app_clients = max(0, self.app_clients - 1)

    @property
    def away(self) -> bool:
        return self.app_clients == 0


def local_now(settings: Settings, now: datetime | None = None) -> datetime:
    return (now or utcnow()).astimezone(ZoneInfo(settings.user.timezone))


def in_quiet_hours(settings: Settings, now: datetime | None = None) -> bool:
    """Whether ``now`` (UTC) falls in ``[quiet_hours] start``–``end`` local time (may wrap)."""
    quiet = settings.quiet_hours
    if not quiet.enabled:
        return False
    current = local_now(settings, now).time()
    start = time.fromisoformat(quiet.start)
    end = time.fromisoformat(quiet.end)
    if start == end:
        return False
    if start < end:
        return start <= current < end
    return current >= start or current < end


class NotificationRouter:
    def __init__(
        self,
        store: NotificationStore,
        voice: VoiceBridge,
        settings: Callable[[], Settings],
        presence: Presence,
        *,
        clock: Callable[[], datetime] = utcnow,
    ) -> None:
        self._store = store
        self._voice = voice
        self._settings = settings
        self._presence = presence
        self._clock = clock
        self._last_spoken: datetime | None = None

    def channels(self, draft: NotificationDraft, *, speak: bool) -> list[Channel]:
        """Where ``draft`` goes now. ``speak`` asks for speech (briefs and high priority)."""
        settings = self._settings()
        now = self._clock()
        quiet = in_quiet_hours(settings, now)
        high = draft.priority == "high"
        channels: list[Channel] = ["app"]
        wants_voice = high or (speak and draft.priority == "normal")
        if wants_voice and self._voice.status.running:
            limited = self._last_spoken is not None and now - self._last_spoken < SPEECH_RATE_LIMIT
            if high or (not quiet and not limited):
                channels.append("voice")
        telegram_ready = settings.telegram.enabled and settings.telegram.allowed_chat_id
        if telegram_ready and (
            high or (draft.priority == "normal" and self._presence.away and not quiet)
        ):
            channels.append("telegram")
        return channels

    async def deliver(
        self, draft: NotificationDraft, *, speakable: str | None = None, speak: bool = False
    ) -> Notification | None:
        """Persist, broadcast and route ``draft``. ``None`` if its ``dedupe_key`` was seen."""
        channels = self.channels(draft, speak=speak)
        notification = await self._store.create(
            kind=draft.kind,
            title=draft.title,
            body=draft.body,
            priority=draft.priority,
            link=draft.link,
            delivered_via=channels,
            dedupe_key=draft.dedupe_key,
        )
        if notification is None:
            return None
        if "voice" in channels:
            self._last_spoken = self._clock()
            text = speakable or f"{draft.title}. {draft.body}"
            try:
                await self._voice.say(text, reply_id=notification.id)
            except Exception as exc:  # speech is best effort; the app still has it
                log.warning("notify.speak_failed", error=repr(exc)[:200])
        log.info(
            "notify.delivered",
            kind=draft.kind,
            priority=draft.priority,
            channels=channels,
            notification_id=notification.id,
        )
        return notification
