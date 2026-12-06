"""Voice-mode effects after synthesis: pitch → shelves → compressor → drive → reverb → gain →
limiter. The filters use pedalboard (optional; GPL-3.0 like piper-tts).

Pitch is varispeed: the sentence is resampled (numpy, ~1 ms), and :func:`tts_speed` makes the
synthesizer speak faster or slower by the same ratio so the timing stays as set. It moves the
formants too (a bigger voice down, a brighter one up), which suits the modes, and is ~40x
cheaper than a formant-preserving pitch shifter, keeping effects within 30 ms per sentence.

Every chain ends with a clipping guard (peak ≤ -1 dBFS). Without pedalboard, or if it fails,
only pitch and the guard run and a warning is logged once: voice never breaks because of effects.
"""

from __future__ import annotations

import threading
from typing import Any

import numpy as np
import structlog

from voice.audio import Float32
from voice.ipc import FxConfig

log = structlog.get_logger(__name__)

PEAK = 10 ** (-1 / 20)
"""-1 dBFS."""
LOW_SHELF_HZ = 220.0
HIGH_SHELF_HZ = 3200.0

_warned = threading.Event()


def guard(audio: Float32) -> Float32:
    """Scale down so the peak is at most -1 dBFS (never up)."""
    if audio.size == 0:
        return audio
    peak = float(np.max(np.abs(audio)))
    if peak > PEAK:
        audio = audio * (PEAK / peak)
    return audio.astype(np.float32, copy=False)


def pitch_ratio(semitones: float) -> float:
    return float(2 ** (semitones / 12))


def tts_speed(speed: float, fx: FxConfig, *, clear: bool = False) -> float:
    """The speed to synthesize at so that, after the varispeed pitch shift, it sounds ``speed``."""
    if clear or not fx.pitch_semitones:
        return speed
    return min(2.0, max(0.5, speed / pitch_ratio(fx.pitch_semitones)))


def varispeed(audio: Float32, semitones: float) -> Float32:
    """Shift pitch by resampling (length changes by the inverse ratio)."""
    if not semitones or audio.size == 0:
        return audio
    ratio = pitch_ratio(semitones)
    count = max(1, round(audio.size / ratio))
    positions = np.arange(count, dtype=np.float64) * ratio
    return np.interp(positions, np.arange(audio.size), audio).astype(np.float32)


def pedalboard_available() -> bool:
    try:
        import pedalboard  # noqa: F401
    except ImportError:
        return False
    return True


def _warn_once(reason: str) -> None:
    if not _warned.is_set():
        _warned.set()
        log.warning("voice.fx_unavailable", reason=reason)


class FxChain:
    """Effects for one mode at one sample rate; call it with a sentence's audio."""

    def __init__(self, fx: FxConfig, rate: int) -> None:
        self.fx = fx
        self.rate = rate
        self._board: Any = None
        if fx.neutral or fx == FxConfig(pitch_semitones=fx.pitch_semitones):
            return  # nothing for pedalboard to do
        try:
            self._board = _build(fx)
        except ImportError:
            _warn_once("pedalboard isn't installed: `uv sync --extra voice`")
        except Exception as exc:  # a broken install must not break voice
            _warn_once(repr(exc)[:200])

    @property
    def active(self) -> bool:
        return self._board is not None

    def __call__(self, audio: Float32, *, clear: bool = False) -> Float32:
        if not clear:
            audio = varispeed(audio, self.fx.pitch_semitones)
        if self._board is not None and not clear and audio.size:
            try:
                out = self._board(audio.astype(np.float32, copy=False), self.rate, reset=True)
                audio = np.asarray(out, dtype=np.float32).reshape(-1)
            except Exception as exc:
                _warn_once(repr(exc)[:200])
                self._board = None
        return guard(audio)


def _build(fx: FxConfig) -> Any:
    from pedalboard import (  # type: ignore[attr-defined]
        Compressor,
        Distortion,
        Gain,
        HighShelfFilter,
        Limiter,
        LowShelfFilter,
        Pedalboard,
        Reverb,
    )

    stages: list[Any] = []
    if fx.low_shelf_db:
        stages.append(LowShelfFilter(cutoff_frequency_hz=LOW_SHELF_HZ, gain_db=fx.low_shelf_db))
    if fx.high_shelf_db:
        stages.append(HighShelfFilter(cutoff_frequency_hz=HIGH_SHELF_HZ, gain_db=fx.high_shelf_db))
    if fx.compressor:
        stages.append(Compressor(threshold_db=-20, ratio=3, attack_ms=5, release_ms=80))
    if fx.drive_db:
        stages.append(Distortion(drive_db=fx.drive_db))
        stages.append(Gain(gain_db=-fx.drive_db / 2))  # drive adds level; keep loudness steady
    if fx.reverb_mix:
        stages.append(Reverb(room_size=0.18, damping=0.6, wet_level=fx.reverb_mix, dry_level=1.0))
    if fx.gain_db:
        stages.append(Gain(gain_db=fx.gain_db))
    stages.append(Limiter(threshold_db=-2.0, release_ms=60))
    return Pedalboard(stages)
