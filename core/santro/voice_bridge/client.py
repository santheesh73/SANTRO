"""Core ↔ voice process bridge.

Extension point: P7 replaces :class:`VoiceBridge`'s internals with the ZeroMQ client that spawns
``python -m voice``. Until then (or whenever the ``voice`` extra is not installed) voice reports
``available=false`` with a reason, as the kickoff requires, and commands that need the voice
process return ``unavailable``.
"""

from __future__ import annotations

from santro.api.errors import SantroError
from santro.api.schemas import VoiceStatus
from santro.bus import EventBus
from santro.bus.events import VoiceStateData, VoiceStateEvent

UNAVAILABLE_REASON = "The voice process is not installed yet (arrives in phase P7)."


class VoiceBridge:
    def __init__(self, bus: EventBus, *, reason: str = UNAVAILABLE_REASON) -> None:
        self._bus = bus
        self._status = VoiceStatus(running=False, state="disabled", available=False, reason=reason)

    @property
    def status(self) -> VoiceStatus:
        return self._status

    def _require_available(self) -> None:
        if not self._status.available:
            raise SantroError("unavailable", self._status.reason or "Voice is unavailable")

    def _set(self, **changes: object) -> VoiceStatus:
        previous = self._status.state
        self._status = self._status.model_copy(update=changes)
        if self._status.state != previous:
            self._bus.publish(VoiceStateEvent(data=VoiceStateData(state=self._status.state)))
        return self._status

    async def start(self) -> VoiceStatus:
        self._require_available()
        return self._status

    async def stop(self) -> VoiceStatus:
        return self._status

    async def mute(self) -> VoiceStatus:
        self._require_available()
        return self._status

    async def unmute(self) -> VoiceStatus:
        self._require_available()
        return self._status

    async def ptt_start(self) -> VoiceStatus:
        self._require_available()
        return self._status

    async def ptt_stop(self) -> VoiceStatus:
        return self._status

    async def stop_activity(self) -> bool:
        """Kill switch: stop TTS and clear the queue. Returns whether anything was stopped."""
        if self._status.state in ("listening", "thinking", "speaking"):
            self._set(state="idle")
            return True
        return False
