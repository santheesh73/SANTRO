"""Barge-in: the user talking over Santro stops the speech and starts listening.

Echo safety while the speaker plays:

* a higher VAD threshold than normal listening (``threshold``, default 0.85),
* ``min_ms`` of consecutive speech frames (default 96 ms), and
* a ``grace_ms`` window after playback starts in which nothing triggers (speaker onset echo).

Reaction time = trigger time − first frame of the speech run; with 32 ms frames and the
defaults that's ~96 ms, plus ≤ 20 ms for the player to go silent (target < 150 ms).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum

from voice.audio import FRAME_MS


class Phase(Enum):
    OFF = "off"  # not playing
    GRACE = "grace"  # playing, inside the echo grace window
    ARMED = "armed"  # playing, listening for the user
    TRIGGERED = "triggered"


@dataclass
class BargeInDetector:
    threshold: float = 0.85
    min_ms: int = 96
    grace_ms: int = 300
    enabled: bool = True
    phase: Phase = Phase.OFF
    reaction_ms: int | None = None
    _started_ms: int = field(default=0, init=False)
    _run_start_ms: int | None = field(default=None, init=False)
    _run_frames: int = field(default=0, init=False)

    def start_playback(self, now_ms: int) -> None:
        self.phase = Phase.GRACE if self.grace_ms else Phase.ARMED
        self._started_ms = now_ms
        self._run_start_ms, self._run_frames = None, 0
        self.reaction_ms = None

    def stop_playback(self) -> None:
        self.phase = Phase.OFF
        self._run_start_ms, self._run_frames = None, 0

    def update(self, prob: float, now_ms: int) -> bool:
        """Feed one frame's speech probability; ``True`` exactly once when barge-in fires."""
        if not self.enabled or self.phase in (Phase.OFF, Phase.TRIGGERED):
            return False
        if self.phase is Phase.GRACE:
            if now_ms - self._started_ms < self.grace_ms:
                return False
            self.phase = Phase.ARMED
        if prob < self.threshold:
            self._run_start_ms, self._run_frames = None, 0
            return False
        if self._run_start_ms is None:
            self._run_start_ms = now_ms
        self._run_frames += 1
        if self._run_frames * FRAME_MS >= self.min_ms:
            self.phase = Phase.TRIGGERED
            self.reaction_ms = now_ms - self._run_start_ms + FRAME_MS
            return True
        return False
