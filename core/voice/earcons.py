"""Short switch sounds per mode, generated with numpy (≤ 400 ms; no recorded audio)."""

from __future__ import annotations

import numpy as np

from voice.audio import Float32

RATE = 24_000


def _tone(freq_start: float, freq_end: float, ms: int, *, harmonics: int = 1) -> Float32:
    n = int(RATE * ms / 1000)
    freq = np.linspace(freq_start, freq_end, n)
    phase = 2 * np.pi * np.cumsum(freq) / RATE
    wave = sum(np.sin(phase * k) / k for k in range(1, harmonics + 1))
    attack = min(n, int(RATE * 0.01))
    envelope = np.ones(n)
    envelope[:attack] = np.linspace(0, 1, attack)
    envelope *= np.exp(-np.linspace(0, 4, n))
    return (0.25 * wave * envelope).astype(np.float32)


def _gap(ms: int) -> Float32:
    return np.zeros(int(RATE * ms / 1000), dtype=np.float32)


def earcon(mode_id: str) -> Float32:
    """The sound for ``mode_id`` at :data:`RATE` (custom modes get Normal's)."""
    if mode_id == "monster":
        sound = _tone(140, 70, 340, harmonics=4)  # low, rough, falling
    elif mode_id == "light":
        sound = np.concatenate([_tone(880, 880, 120), _gap(30), _tone(1320, 1320, 180)])
    elif mode_id == "work":
        sound = np.concatenate([_tone(1000, 1000, 60), _gap(50), _tone(1000, 1000, 60)])
    else:
        sound = _tone(660, 660, 200, harmonics=2)
    peak = float(np.max(np.abs(sound))) or 1.0
    return (sound * (0.5 / peak)).astype(np.float32)
