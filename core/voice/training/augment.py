"""Numpy augmentation: placement in the window, gain, background noise, reverb, noise clips."""

from __future__ import annotations

import numpy as np
import numpy.typing as npt

from voice.audio import SAMPLE_RATE

Float = npt.NDArray[np.float32]

# 28 × 80 ms chunks ≈ 2.24 s: 19 embeddings, of which the model sees the last 16.
CLIP_SAMPLES = 28 * 1280


def noise(kind: str, n: int, rng: np.random.Generator) -> Float:
    """white / pink / brown noise, unit RMS."""
    white = rng.standard_normal(n)
    if kind == "white":
        out = white
    else:
        spectrum = np.fft.rfft(white)
        freqs = np.fft.rfftfreq(n)
        freqs[0] = freqs[1] if len(freqs) > 1 else 1.0
        spectrum /= np.sqrt(freqs) if kind == "pink" else freqs
        out = np.fft.irfft(spectrum, n)
    out = out / (np.sqrt(np.mean(out**2)) + 1e-9)
    return np.asarray(out, dtype=np.float32)


def rms(x: Float) -> float:
    return float(np.sqrt(np.mean(np.square(x)) + 1e-12))


def place(
    clip: Float, rng: np.random.Generator, *, align_end: bool, jitter_s: float = 0.3
) -> Float:
    """Fit ``clip`` into a CLIP_SAMPLES window.

    Positives end near the end of the window (the live model sees the most recent ~2 s, so it
    should fire just after the phrase ends); negatives go anywhere.
    """
    clip = clip[-CLIP_SAMPLES:]
    out = np.zeros(CLIP_SAMPLES, dtype=np.float32)
    room = CLIP_SAMPLES - len(clip)
    if align_end:
        offset = room - int(rng.uniform(0, min(jitter_s * SAMPLE_RATE, room)))
    else:
        offset = int(rng.integers(0, room + 1))
    out[offset : offset + len(clip)] = clip
    return out


def reverb(x: Float, rng: np.random.Generator) -> Float:
    """Convolve with a synthetic room impulse response (exponentially decaying noise)."""
    rt60 = rng.uniform(0.15, 0.8)
    n = int(SAMPLE_RATE * rt60)
    t = np.arange(n) / SAMPLE_RATE
    rir = rng.standard_normal(n) * np.exp(-6.9 * t / rt60)
    rir[0] = 1.0
    rir /= np.sqrt(np.sum(rir**2))
    wet = np.convolve(x, rir)[: len(x)]
    mix = rng.uniform(0.2, 0.7)
    return ((1 - mix) * x + mix * wet).astype(np.float32)


def augment(
    clip: Float,
    rng: np.random.Generator,
    *,
    background: list[Float] | None = None,
    snr_db: tuple[float, float] = (3.0, 25.0),
) -> Float:
    """Random gain, optional reverb, and background noise at a random SNR."""
    x = clip.astype(np.float32)
    if rng.random() < 0.4:
        x = reverb(x, rng)
    level = rms(x)
    if level > 1e-6:
        x = x / level * 10 ** (rng.uniform(-30, -12) / 20)  # speech at -30..-12 dBFS
    if rng.random() < 0.85:
        if background and rng.random() < 0.6:
            source = background[int(rng.integers(0, len(background)))]
            start = int(rng.integers(0, max(1, len(source) - len(x))))
            bg = np.resize(source[start : start + len(x)], len(x)).astype(np.float32)
            bg /= rms(bg) + 1e-9
        else:
            bg = noise(str(rng.choice(["white", "pink", "brown"])), len(x), rng)
        speech_level = rms(x) if rms(x) > 1e-6 else 10 ** (-25 / 20)
        snr = rng.uniform(*snr_db)
        x = x + bg * speech_level / (10 ** (snr / 20))
    return np.clip(x, -1.0, 1.0).astype(np.float32)


def to_int16(x: Float) -> npt.NDArray[np.int16]:
    return (np.clip(x, -1.0, 1.0) * 32767).astype(np.int16)
