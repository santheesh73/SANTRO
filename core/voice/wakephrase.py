"""``python -m voice wakephrase``: measure the wake word on your own voice.

For each attempt it records a few seconds and shows what the two stages of waking made of it:
the wake model's best score against the threshold you have set, and what Whisper heard with
the verdict of the wake-phrase check. Everything stays on screen: nothing is written to the logs.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

import numpy as np

from voice.audio import FRAME_MS, Int16, to_float
from voice.stt import Transcriber
from voice.wakecheck import strip_wake_phrase

REFRACTORY_MS = 2000  # one wake per phrase: ignore the model for this long after it fires


class Detector(Protocol):
    name: str
    threshold: float

    def __call__(self, samples: Int16) -> float: ...

    def reset(self) -> None: ...


@dataclass(frozen=True)
class Attempt:
    peak_score: float
    wakes: int  # times the model would have woken Santro in this recording
    transcript: str
    passed: bool  # the transcript starts with the wake phrase


def evaluate(
    frames: Sequence[Int16], wake: Detector, stt: Transcriber, wakeword: str, *, verify: bool = True
) -> Attempt:
    """Score one recording like the live pipeline does, then transcribe and check it."""
    wake.reset()
    peak, wakes, quiet_until = 0.0, 0, 0
    for index, frame in enumerate(frames):
        score = wake(frame)
        peak = max(peak, score)
        if score >= wake.threshold and index >= quiet_until:
            wakes += 1
            quiet_until = index + REFRACTORY_MS // FRAME_MS
    transcript = ""
    if verify and frames:
        transcript = stt.transcribe(to_float(np.concatenate(frames)), partial=False)
    return Attempt(
        round(peak, 3), wakes, transcript, strip_wake_phrase(transcript, wakeword) is not None
    )


def summary(attempts: Sequence[Attempt]) -> str:
    total = len(attempts)
    if total == 0:
        return "No attempts."
    woke = sum(a.wakes > 0 for a in attempts)
    passed = sum(a.wakes > 0 and a.passed for a in attempts)
    heard = sum(a.passed for a in attempts)
    lines = [
        f"The model woke on {woke} of {total}.",
        f"The phrase check accepted {passed} of {total} (that is how many Santro would answer).",
        f"Whisper heard the phrase in {heard} of {total}.",
    ]
    if woke < total:
        lines.append(
            "Missed wakes: the model scored below the threshold, so raise [voice] sensitivity."
        )
    if woke > passed:
        lines.append("Dropped wakes: the model fired but Whisper did not hear the phrase.")
    return "\n".join(lines)


def build(
    wakeword: str, model_dir: Path, wakeword_dir: Path, sensitivity: float, stt: Transcriber
) -> tuple[Detector, Transcriber]:
    from voice.wakeword import WakeWordDetector, resolve_models, sensitivity_to_threshold

    files = resolve_models(model_dir, wakeword_dir, wakeword)
    detector = WakeWordDetector(files, sensitivity_to_threshold(sensitivity))
    return detector, stt


def run(
    *,
    attempts: int,
    seconds: float,
    device: str | None,
    wakeword: str,
    sensitivity: float,
    model_dir: Path,
    wakeword_dir: Path,
    stt: Transcriber,
    record: Callable[[str | None, float], list[Int16]] | None = None,
    ask: Callable[[str], str] = input,
) -> int:
    from voice.mictest import record as mic_record

    recorder = record or (lambda dev, secs: asyncio.run(mic_record(dev, secs)))
    detector, stt = build(wakeword, model_dir, wakeword_dir, sensitivity, stt)
    if detector.name != wakeword:
        print(
            f"Note: {wakeword}.onnx is not installed, so this tests the fallback "
            f"({detector.name}). The phrase check is off for the fallback."
        )
    print(f"Wake model: {detector.name} · threshold {detector.threshold:.2f}")
    print("Say “hey santro, what time is it” after each Enter. Type q then Enter to stop.\n")
    results: list[Attempt] = []
    for number in range(1, attempts + 1):
        if (
            ask(f"Attempt {number}/{attempts}: press Enter, then speak ({seconds:.0f} s)… ").strip()
            == "q"
        ):
            break
        frames = recorder(device, seconds)
        result = evaluate(frames, detector, stt, wakeword, verify=detector.name == wakeword)
        results.append(result)
        verdict = "woke" if result.wakes else "no wake"
        check = "phrase heard" if result.passed else "phrase NOT heard"
        print(f"  model: {verdict} (best score {result.peak_score:.2f}) · Whisper: {check}")
        print(f"  heard: “{result.transcript}”")
    print("\n" + summary(results))
    return 0
