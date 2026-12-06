"""Auto-switch voice modes on a schedule (``[modes.auto_switch]``), checked every minute.

A switch happens only when a rule's window starts or ends (a *boundary*): starting a window
switches to its mode, ending one goes back to Normal. A manual switch in between holds until the
next boundary. Rules are in the user's local time; a window may wrap past midnight (``days``
then name the day it starts). The first matching rule wins.

Each switch posts a low-priority notification (app only, never spoken). The voice process
announces it in the new voice like any switch, except during quiet hours.
"""

from __future__ import annotations

from datetime import datetime, time, timedelta

import structlog

from santro.api.errors import SantroError
from santro.api.schemas import ModeRule, Settings
from santro.modes import ModeManager
from santro.proactive.notify import NotificationRouter, local_now
from santro.proactive.sdk import NotificationDraft

log = structlog.get_logger(__name__)

JOB_ID = "modes:auto"
INTERVAL_S = 60
WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
Window = tuple[int, str] | None
"""(rule index, the date its window started), or None outside every rule."""


def current_window(
    settings: Settings, now: datetime | None = None
) -> tuple[Window, ModeRule | None]:
    local = local_now(settings, now)
    today, yesterday = WEEKDAYS[local.weekday()], WEEKDAYS[(local.weekday() - 1) % 7]
    for index, rule in enumerate(settings.modes.auto_switch.rules):
        start, end = time.fromisoformat(rule.start), time.fromisoformat(rule.end)
        clock = local.time()
        if start == end:
            continue
        if start < end:
            if today in rule.days and start <= clock < end:
                return (index, local.date().isoformat()), rule
        elif clock >= start and today in rule.days:
            return (index, local.date().isoformat()), rule
        elif clock < end and yesterday in rule.days:
            return (index, (local.date() - timedelta(days=1)).isoformat()), rule
    return None, None


class ModeScheduler:
    def __init__(self, modes: ModeManager, router: NotificationRouter) -> None:
        self._modes = modes
        self._router = router
        self._window: Window | bool = False  # False: not checked yet

    async def tick(self, now: datetime | None = None) -> str | None:
        """Switch if a boundary was crossed since the last tick; returns the mode switched to."""
        settings = self._modes.settings
        if not settings.modes.auto_switch.enabled:
            self._window = False
            return None
        window, rule = current_window(settings, now)
        if window == self._window:
            return None
        first, self._window = self._window is False, window
        if first and rule is None:
            return None  # starting up outside every rule: leave the mode as it is
        target = rule.mode if rule is not None else "normal"
        if self._modes.active_id == target:
            return None
        try:
            info = await self._modes.switch(target, source="auto")
        except SantroError as exc:
            log.warning("modes.auto_switch_failed", mode=target, error=exc.message)
            return None
        why = f"{rule.start}–{rule.end}" if rule is not None else "the scheduled window ended"
        await self._router.deliver(
            NotificationDraft(
                kind="system",
                title=f"{info.name} mode",
                body=f"Switched automatically ({why}). Say “normal mode” to change it back.",
                priority="low",
                dedupe_key=f"modes:auto:{target}:{window}",
            )
        )
        log.info("modes.auto_switched", mode=target, rule=None if window is None else window[0])
        return target
