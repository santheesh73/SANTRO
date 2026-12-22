"""Speaker output with a fast, thread-safe stop (for barge-in: well under 150 ms).

Audio is written in 20 ms blocks from the PortAudio callback; ``stop()`` makes the next block
silent and ends the stream, so the stop latency is one block plus the device buffer. ``duck()``
lowers the volume the same way while a possible interruption is being checked.
"""

from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import Callable
from typing import Any, Protocol

import numpy as np

from voice.audio import Float32, resample, rms_level

BLOCK_MS = 20
DUCKED_GAIN = 0.4
"""Low enough to notice, loud enough to follow: most wakes over a reply are false alarms."""

LevelSink = Callable[[float], None]


class Player(Protocol):
    async def play(self, audio: Float32, rate: int, on_level: LevelSink | None = None) -> bool:
        """Play to the end (``True``) or until :meth:`stop` (``False``)."""

    def stop(self) -> None: ...

    def duck(self, on: bool) -> None:
        """Play quietly (``True``) or at full volume again."""

    @property
    def playing(self) -> bool: ...


class SoundDevicePlayer:
    def __init__(self, device: str | None = None) -> None:
        self.device = device
        self._stop = threading.Event()
        self._playing = False
        self._gain = 1.0

    @property
    def playing(self) -> bool:
        return self._playing

    def stop(self) -> None:
        self._stop.set()

    def duck(self, on: bool) -> None:
        self._gain = DUCKED_GAIN if on else 1.0

    async def play(self, audio: Float32, rate: int, on_level: LevelSink | None = None) -> bool:
        import sounddevice as sd

        loop = asyncio.get_running_loop()
        done = asyncio.Event()
        self._stop.clear()
        try:
            stream_rate = rate
            sd.check_output_settings(device=self.device, samplerate=rate, channels=1)
        except Exception:  # device can't do the TTS rate: resample to its default
            stream_rate = int(sd.query_devices(self.device, "output")["default_samplerate"])
            audio = resample(audio, rate, stream_rate)
        block = stream_rate * BLOCK_MS // 1000
        position = 0
        completed = True
        gain = self._gain

        def callback(out: Any, frames: int, _time: Any, _status: Any) -> None:
            nonlocal position, completed, gain
            if self._stop.is_set():
                completed = False
                out.fill(0)
                raise sd.CallbackStop
            chunk = audio[position : position + frames]
            if gain != 1.0 or self._gain != 1.0:  # fade over one block: a jump would click
                chunk = chunk * np.linspace(gain, self._gain, len(chunk), dtype=np.float32)
                gain = self._gain
            out[: len(chunk), 0] = chunk
            out[len(chunk) :, 0] = 0
            position += frames
            if on_level is not None:
                loop.call_soon_threadsafe(on_level, rms_level(chunk))
            if position >= len(audio):
                raise sd.CallbackStop

        def finished() -> None:
            # Must return None: sounddevice calls this through CFFI with a ``void`` return type,
            # and any other value is an error (a pop-up on Windows, where the voice process has
            # no console). A lambda here returned call_soon_threadsafe's Handle.
            loop.call_soon_threadsafe(done.set)

        self._playing = True
        try:
            with sd.OutputStream(
                samplerate=stream_rate,
                channels=1,
                dtype="float32",
                blocksize=block,
                latency="low",
                device=self.device,
                callback=callback,
                finished_callback=finished,
            ):
                await done.wait()
        finally:
            self._playing = False
        return completed and not self._stop.is_set()


class FakePlayer:
    """Plays nothing but takes the audio's duration (``speed`` > 1 runs faster), in 20 ms steps."""

    def __init__(self, speed: float = 1.0) -> None:
        self.speed = speed
        self._stop = threading.Event()
        self._playing = False
        self.played_ms = 0
        self.stopped_at: list[int] = []
        self.ducks: list[bool] = []

    @property
    def playing(self) -> bool:
        return self._playing

    def stop(self) -> None:
        self._stop.set()

    def duck(self, on: bool) -> None:
        self.ducks.append(on)

    async def play(self, audio: Float32, rate: int, on_level: LevelSink | None = None) -> bool:
        self._stop.clear()
        self._playing = True
        block = rate * BLOCK_MS // 1000
        due = time.perf_counter()
        try:
            for start in range(0, len(audio), block):
                if self._stop.is_set():
                    self.stopped_at.append(start * 1000 // rate)
                    return False
                if on_level is not None:
                    on_level(rms_level(audio[start : start + block]))
                due += BLOCK_MS / 1000 / self.speed
                # Windows' event loop can end a sleep shorter than its 16 ms clock tick at once.
                while (left := due - time.perf_counter()) > 0:  # noqa: ASYNC110 - no event to await
                    await asyncio.sleep(left)
                self.played_ms += BLOCK_MS
            return True
        finally:
            self._playing = False


def silence(ms: int, rate: int = 16_000) -> Float32:
    return np.zeros(rate * ms // 1000, dtype=np.float32)
