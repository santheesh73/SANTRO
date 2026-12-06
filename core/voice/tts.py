"""Text-to-speech: Kokoro (turbo/balanced) or Piper (lite), both on onnxruntime.

Each engine turns one sentence into float32 audio at its own sample rate; the player handles
device rates.
"""

from __future__ import annotations

from pathlib import Path
from typing import Protocol

import numpy as np

from voice.audio import Float32
from voice.voices import kokoro_files, piper_files


class Synthesizer(Protocol):
    sample_rate: int

    def synthesize(self, text: str, *, speed: float = 1.0, style: Float32 | None = None) -> Float32:
        """``speed`` 1.0 = natural; ``style`` is a Kokoro voice style (blends), else ignored."""
        ...


def kokoro_lang(voice: str) -> str:
    """Kokoro voice prefixes: a = American, b = British English."""
    return {"b": "en-gb"}.get(voice[:1], "en-us")


class KokoroTTS:
    sample_rate = 24_000

    def __init__(self, voice: str, *, model_dir: Path, profile: str) -> None:
        from kokoro_onnx import Kokoro

        model, voices = kokoro_files(model_dir, profile)
        if not model.exists() or not voices.exists():
            raise FileNotFoundError(
                f"Kokoro model missing ({model.name}). Run `uv run python -m voice setup`."
            )
        self._kokoro = Kokoro(str(model), str(voices))
        if voice not in self._kokoro.get_voices():
            raise ValueError(f"Unknown Kokoro voice {voice!r}")
        self.voice = voice
        self.lang = kokoro_lang(voice)

    def blend(self, parts: list[tuple[str, float]]) -> Float32:
        """A weighted mix of voice styles (weights normalised); unknown voices raise."""
        known = set(self._kokoro.get_voices())
        missing = [name for name, _ in parts if name not in known]
        if missing:
            raise ValueError(f"Unknown Kokoro voice {missing[0]!r}")
        total = sum(weight for _, weight in parts)
        styles = [self._kokoro.get_voice_style(name) * (weight / total) for name, weight in parts]
        return np.asarray(sum(styles), dtype=np.float32)

    def synthesize(self, text: str, *, speed: float = 1.0, style: Float32 | None = None) -> Float32:
        voice: str | Float32 = self.voice if style is None else style
        audio, rate = self._kokoro.create(text, voice=voice, speed=speed, lang=self.lang)
        self.sample_rate = int(rate)
        return np.asarray(audio, dtype=np.float32)


class PiperTTS:
    sample_rate = 22_050

    def __init__(self, voice: str, *, model_dir: Path) -> None:
        from piper import PiperVoice

        model, config = piper_files(model_dir, voice)
        if not model.exists() or not config.exists():
            raise FileNotFoundError(
                f"Piper voice {voice} missing. Run `uv run python -m voice setup`."
            )
        self._voice = PiperVoice.load(str(model), config_path=str(config))
        self.sample_rate = int(self._voice.config.sample_rate)

    def synthesize(self, text: str, *, speed: float = 1.0, style: Float32 | None = None) -> Float32:
        from piper import SynthesisConfig

        config = SynthesisConfig(length_scale=1.0 / speed)
        chunks = [c.audio_float_array for c in self._voice.synthesize(text, syn_config=config)]
        if not chunks:
            return np.zeros(0, dtype=np.float32)
        return np.concatenate(chunks).astype(np.float32)


class FakeTTS:
    """A soft tone, 40 ms per character (capped at 3 s): realistic timing without a model."""

    sample_rate = 16_000

    def __init__(self, ms_per_char: int = 40, max_ms: int = 3000, voice: str = "fake") -> None:
        self.voice = voice
        self.ms_per_char = ms_per_char
        self.max_ms = max_ms
        self.spoken: list[str] = []
        self.speeds: list[float] = []

    def synthesize(self, text: str, *, speed: float = 1.0, style: Float32 | None = None) -> Float32:
        self.spoken.append(text)
        self.speeds.append(speed)
        ms = min(self.max_ms, max(120, round(len(text) * self.ms_per_char / speed)))
        t = np.arange(int(self.sample_rate * ms / 1000)) / self.sample_rate
        return (0.1 * np.sin(2 * np.pi * 220 * t)).astype(np.float32)
