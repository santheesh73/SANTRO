"""A voice mode as stored in ``presets/<id>.toml`` and ``~/.santro/modes/<id>.toml``."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from santro.api.schemas import ModeFx, ModeId, ModeUi

Engine = Literal["kokoro", "piper"]
ALL_ENGINES: tuple[Engine, ...] = ("kokoro", "piper")


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class BlendPart(_Strict):
    """One Kokoro voice in a blend; weights are normalised to sum to 1."""

    voice: str
    weight: float = Field(gt=0, le=1)


class PresetTts(_Strict):
    """The voice per engine. ``None`` means "the Normal voice" (``models.tts_voice``)."""

    kokoro_voice: str | None = None
    kokoro_blend: list[BlendPart] | None = Field(default=None, min_length=2, max_length=4)
    piper_model: str | None = None
    speed: float = Field(1.0, ge=0.7, le=1.4)

    @field_validator("kokoro_blend", mode="before")
    @classmethod
    def _empty_is_none(cls, value: object) -> object:
        return None if value == [] else value  # TOML has no null: [] means "no blend"


class PresetStyle(_Strict):
    overlay: str | None = None
    """Wording overlay: a file in ``santro/brain/prompts/modes/`` (built-ins) or inline text."""
    max_spoken_sentences: int = Field(2, ge=1, le=6)


class VoiceMode(_Strict):
    id: ModeId
    name: str = Field(min_length=1, max_length=40)
    tagline: str = Field(max_length=120)
    engines: list[Engine] = Field(default_factory=lambda: list(ALL_ENGINES), min_length=1)
    """Engines this mode can speak with; on any other it is unavailable."""
    tts: PresetTts = Field(default_factory=PresetTts)
    fx: ModeFx = Field(default_factory=ModeFx)
    style: PresetStyle = Field(default_factory=PresetStyle)
    ui: ModeUi
    earcon: bool = True
    """Play a short generated tone when switching to this mode (if ``modes.earcons``)."""
    confirmations: list[str] = Field(default_factory=list, max_length=10)
    """Spoken in the new voice after a switch; one is picked at random."""
    sample: str = "Here's how I sound in this mode."
    """What a preview says when no text is given."""
