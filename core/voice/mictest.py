"""``python -m voice mic``: record a few seconds and say plainly whether Santro hears you.

It answers the questions behind "voice doesn't work": does audio arrive at all, is it pure
silence (on Windows, what you get when microphone privacy blocks desktop apps), is it too quiet,
and does the speech detector hear speech in it.
"""

from __future__ import annotations

import asyncio
import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass

import numpy as np

from voice.audio import FRAME_MS, Int16

SPEECH_PROBABILITY = 0.5
QUIET_DBFS = -45.0


@dataclass(frozen=True)
class MicReport:
    seconds: float
    peak_dbfs: float
    rms_dbfs: float
    speech_ms: int
    verdict: str
    ok: bool


def dbfs(value: float) -> float:
    return 20 * math.log10(value / 32768.0) if value > 0 else -math.inf


def analyse(frames: Sequence[Int16], vad: Callable[[Int16], float]) -> MicReport:
    if not frames:
        return MicReport(0.0, -math.inf, -math.inf, 0, NO_AUDIO, False)
    audio = np.concatenate(frames).astype(np.float64)
    peak = float(np.max(np.abs(audio)))
    rms = float(np.sqrt(np.mean(audio**2)))
    speech_ms = sum(FRAME_MS for frame in frames if vad(frame) >= SPEECH_PROBABILITY)
    seconds = len(audio) / 16_000
    if peak == 0:
        verdict, ok = SILENT, False
    elif dbfs(peak) < QUIET_DBFS:
        verdict, ok = TOO_QUIET, False
    elif speech_ms == 0:
        verdict, ok = NO_SPEECH, False
    else:
        verdict, ok = f"Santro hears you: {speech_ms / 1000:.1f} s of speech.", True
    return MicReport(seconds, dbfs(peak), dbfs(rms), speech_ms, verdict, ok)


NO_AUDIO = (
    "No audio arrived from the microphone. Check `python -m voice devices` and "
    "[voice] input_device."
)
SILENT = (
    "Pure silence: the microphone delivers zeros. On Windows this is what happens when "
    'Settings → Privacy & security → Microphone → "Let desktop apps access your microphone" '
    "is off, or the microphone is muted. It can also be the wrong input device."
)
TOO_QUIET = (
    "Sound arrives, but it is very quiet. Raise the microphone level (Windows: Settings → "
    "System → Sound → your microphone → Input volume), move closer, or pick another input "
    "device with [voice] input_device."
)
NO_SPEECH = (
    "Sound arrives, but no speech was detected. Speak during the countdown, a little louder or "
    "closer; if it persists, try another input device."
)


async def record(device: str | None, seconds: float) -> list[Int16]:
    from voice.capture import MicCapture

    capture = MicCapture(device)
    frames: list[Int16] = []
    wanted = int(seconds * 1000 / FRAME_MS)

    async def collect() -> None:
        async for frame in capture.frames():
            frames.append(frame)
            if len(frames) >= wanted:
                return

    try:
        await asyncio.wait_for(collect(), seconds + 5)
    except TimeoutError:
        pass
    finally:
        capture.close()
    return frames


def run(device: str | None, seconds: float = 3.0) -> int:
    from voice.vad import SileroVAD

    print(f"Microphone: {device or 'system default'}")
    print(f"Speak now for {seconds:.0f} seconds (say: “hey jarvis, what time is it”)…")
    frames = asyncio.run(record(device, seconds))
    report = analyse(frames, SileroVAD())
    print(
        f"Recorded {report.seconds:.1f} s · peak {report.peak_dbfs:.0f} dBFS · "
        f"average {report.rms_dbfs:.0f} dBFS · speech {report.speech_ms / 1000:.1f} s"
    )
    print(("✓ " if report.ok else "✗ ") + report.verdict)
    return 0 if report.ok else 1
