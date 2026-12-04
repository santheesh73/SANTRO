"""Evaluate a wake-word model the way it runs live: streamed in 80 ms chunks through
:class:`~voice.wakeword.WakeWordDetector`."""

from __future__ import annotations

from collections.abc import Sequence

import numpy as np
import numpy.typing as npt

from voice.audio import SAMPLE_RATE, Int16
from voice.wakeword import CHUNK, WakeWordDetector

REFRACTORY_S = 1.5  # one utterance can only wake Santro once


def trigger_times(
    detector: WakeWordDetector,
    audio: Int16,
    *,
    threshold: float,
    refractory_s: float = REFRACTORY_S,
) -> list[float]:
    """Seconds at which the detector would wake, with a refractory period after each wake."""
    detector.reset()
    times: list[float] = []
    last = -1e9
    for start in range(0, len(audio) - CHUNK + 1, CHUNK):
        score = detector(audio[start : start + CHUNK])
        now = (start + CHUNK) / SAMPLE_RATE
        if score >= threshold and now - last >= refractory_s:
            times.append(round(now, 2))
            last = now
    return times


def false_triggers_per_hour(count: int, seconds: float) -> float:
    return round(count * 3600 / max(seconds, 1e-9), 2)


def streaming_recall(
    detector: WakeWordDetector,
    positives: Sequence[Int16],
    *,
    threshold: float,
    rng: np.random.Generator,
) -> float:
    """Fraction of held-out wake phrases that wake the detector, each in a few seconds of
    low noise (so the detector's history is realistic before the phrase)."""
    if not positives:
        return 0.0
    hits = 0
    for clip in positives:
        lead = (rng.standard_normal(SAMPLE_RATE * 2) * 60).astype(np.int16)
        tail = (rng.standard_normal(SAMPLE_RATE) * 60).astype(np.int16)
        stream = np.concatenate([lead, clip.astype(np.int16), tail])
        hits += bool(trigger_times(detector, stream, threshold=threshold))
    return round(hits / len(positives), 3)


def mine_false_windows(
    detector: WakeWordDetector, audio: Int16, *, threshold: float, spacing_s: float = 0.4
) -> list[npt.NDArray[np.float32]]:
    """Feature windows on which the detector scores ≥ ``threshold`` in audio that contains no
    wake phrase: exactly the inputs the model gets wrong live (hard negatives)."""
    detector.reset()
    found: list[npt.NDArray[np.float32]] = []
    last = -1e9
    for start in range(0, len(audio) - CHUNK + 1, CHUNK):
        score = detector(audio[start : start + CHUNK])
        now = (start + CHUNK) / SAMPLE_RATE
        if score >= threshold and now - last >= spacing_s:
            found.append(detector.window().copy())
            last = now
    return found
