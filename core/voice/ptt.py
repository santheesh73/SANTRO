"""Push-to-talk: hold to speak (no wake word); the utterance ends on release, or after
``max_hold_s`` if the button is stuck."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass
class PushToTalk:
    max_hold_s: float = 60.0
    pressed: bool = False
    pressed_at: float = 0.0

    def press(self, now: float) -> bool:
        """``True`` if this starts a new utterance (repeated presses are ignored)."""
        if self.pressed:
            return False
        self.pressed, self.pressed_at = True, now
        return True

    def release(self) -> bool:
        """``True`` if an utterance was in progress and should be finalized."""
        was, self.pressed = self.pressed, False
        return was

    def expired(self, now: float) -> bool:
        return self.pressed and now - self.pressed_at >= self.max_hold_s
