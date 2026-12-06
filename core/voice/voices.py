"""The voices Santro offers, and where each engine keeps its files (standard library only).

The core imports this without the voice extra (``GET /voice/voices``, the "use a female voice"
command), and ``python -m voice setup`` uses it to fetch one voice of each gender, so switching
works offline. Any other Kokoro voice or Piper voice still works by name in ``models.tts_voice``;
this is the short list the app shows.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Literal

Engine = Literal["kokoro", "piper"]
Gender = Literal["female", "male"]

KOKORO_FULL = "kokoro-v1.0.onnx"
KOKORO_INT8 = "kokoro-v1.0.int8.onnx"
KOKORO_VOICES = "voices-v1.0.bin"


@dataclass(frozen=True, slots=True)
class Voice:
    id: str
    """The ``models.tts_voice`` value."""
    name: str
    gender: Gender
    accent: str
    engine: Engine

    @property
    def language(self) -> str:
        """BCP 47 tag: ``en-GB`` or ``en-US``."""
        return "en-GB" if self.accent == "British" else "en-US"


CATALOG: tuple[Voice, ...] = (
    # Kokoro (turbo, balanced): every voice is in the one voices file.
    Voice("bm_george", "George", "male", "British", "kokoro"),
    Voice("bm_lewis", "Lewis", "male", "British", "kokoro"),
    Voice("am_michael", "Michael", "male", "American", "kokoro"),
    Voice("am_onyx", "Onyx", "male", "American", "kokoro"),
    Voice("am_fenrir", "Fenrir", "male", "American", "kokoro"),
    Voice("bf_emma", "Emma", "female", "British", "kokoro"),
    Voice("af_heart", "Heart", "female", "American", "kokoro"),
    Voice("af_bella", "Bella", "female", "American", "kokoro"),
    Voice("af_sky", "Sky", "female", "American", "kokoro"),
    Voice("af_nicole", "Nicole", "female", "American", "kokoro"),
    # Piper (lite): one file per voice.
    Voice("en_GB-alan-medium", "Alan", "male", "British", "piper"),
    Voice("en_US-ryan-medium", "Ryan", "male", "American", "piper"),
    Voice("en_GB-jenny_dioco-medium", "Jenny", "female", "British", "piper"),
    Voice("en_US-amy-medium", "Amy", "female", "American", "piper"),
)

DEFAULTS: dict[tuple[Engine, Gender], str] = {
    ("kokoro", "male"): "bm_george",
    ("kokoro", "female"): "bf_emma",
    ("piper", "male"): "en_GB-alan-medium",
    ("piper", "female"): "en_GB-jenny_dioco-medium",
}
"""What "use a male/female voice" picks: British, like the profiles' default voices."""


def engine_of(tts: str) -> Engine:
    """``models.tts`` → the engine that speaks (anything but ``piper`` is Kokoro)."""
    return "piper" if tts == "piper" else "kokoro"


def voices_for(engine: Engine) -> list[Voice]:
    return [v for v in CATALOG if v.engine == engine]


def find(voice_id: str) -> Voice | None:
    return next((v for v in CATALOG if v.id == voice_id), None)


def language_of(voice_id: str, engine: Engine) -> str:
    """``en-GB`` / ``en-US`` for any voice id, catalogued or not."""
    known = find(voice_id)
    if known is not None:
        return known.language
    if engine == "piper":
        return voice_id.split("-", 1)[0].replace("_", "-")
    return "en-GB" if voice_id[:1] == "b" else "en-US"


def gender_voice(engine: Engine, gender: Gender, current: str) -> str:
    """The voice to switch to: the current one if it already has that gender, else the
    engine's default for it."""
    known = find(current)
    if known is not None and known.engine == engine and known.gender == gender:
        return current
    return DEFAULTS[(engine, gender)]


def kokoro_files(model_dir: Path, profile: str) -> tuple[Path, Path]:
    folder = model_dir / "kokoro"
    model = KOKORO_INT8 if profile == "lite" else KOKORO_FULL
    return folder / model, folder / KOKORO_VOICES


def piper_files(model_dir: Path, voice: str) -> tuple[Path, Path]:
    model = model_dir / "piper" / f"{voice}.onnx"
    return model, model.with_suffix(".onnx.json")


def installed(voice_id: str, engine: Engine, model_dir: Path, profile: str) -> bool:
    """Are this voice's files on disk? (Kokoro: the model and the shared voices file.)"""
    if engine == "kokoro":
        return all(path.is_file() for path in kokoro_files(model_dir, profile))
    return all(path.is_file() for path in piper_files(model_dir, voice_id))
