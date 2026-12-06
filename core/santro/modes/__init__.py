"""Voice modes: Monster, Light, Normal and Work change how Santro sounds and how he words things.

A mode never touches tool tiers, approvals, the injection guard, memory rules or the kill switch:
it is a voice (engine voice, speed, effects) plus a wording overlay. See
``docs/features/voice-modes/README.md``.
"""

from santro.modes.manager import ModeManager, ModeSnapshot
from santro.modes.models import VoiceMode
from santro.modes.registry import ModeRegistry

__all__ = ["ModeManager", "ModeRegistry", "ModeSnapshot", "VoiceMode"]
