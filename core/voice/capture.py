"""Microphone input as an async stream of 512-sample int16 frames (16 kHz mono)."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any, Protocol

import numpy as np

from voice.audio import FRAME_MS, FRAME_SAMPLES, SAMPLE_RATE, Int16, frames, read_wav

QUEUE_FRAMES = 200  # ~6 s; older frames are dropped if the pipeline falls behind
SILENT_STREAM_S = 3.0  # a frame is due every 32 ms, in a silent room too


class MicrophoneLostError(Exception):
    """The microphone stopped sending sound: unplugged, or gone after the PC slept."""


class AudioSource(Protocol):
    def frames(self) -> AsyncIterator[Int16]: ...

    def close(self) -> None: ...


class MicCapture:
    def __init__(self, device: str | None = None) -> None:
        self.device = device
        self._stream: Any = None
        self._queue: asyncio.Queue[Int16] = asyncio.Queue(QUEUE_FRAMES)
        self.dropped = 0

    def _push(self, frame: Int16) -> None:
        if self._queue.full():
            self._queue.get_nowait()
            self.dropped += 1
        self._queue.put_nowait(frame)

    async def frames(self) -> AsyncIterator[Int16]:
        """Frames from the microphone. Raises :class:`MicrophoneLostError` when they stop coming:
        an unplugged device ends a stream without an error."""
        import sounddevice as sd

        loop = asyncio.get_running_loop()

        def callback(data: Any, _frames: int, _time: Any, _status: Any) -> None:
            loop.call_soon_threadsafe(self._push, np.array(data[:, 0], dtype=np.int16))

        self._stream = sd.InputStream(
            samplerate=SAMPLE_RATE,
            channels=1,
            dtype="int16",
            blocksize=FRAME_SAMPLES,
            latency="low",
            device=self.device,
            callback=callback,
        )
        self._stream.start()
        try:
            while True:
                try:
                    async with asyncio.timeout(SILENT_STREAM_S):
                        frame = await self._queue.get()
                except TimeoutError:
                    raise MicrophoneLostError("no sound is coming from it any more") from None
                yield frame
        finally:
            self.close()

    def close(self) -> None:
        stream, self._stream = self._stream, None
        if stream is not None:
            with contextlib.suppress(Exception):  # PortAudio may refuse once the device is gone
                stream.stop()
            with contextlib.suppress(Exception):
                stream.close()


class WavCapture:
    """Replays WAV files as if spoken into the mic (tests, ``--fake`` mode), then silence."""

    def __init__(self, *paths: Path, speed: float = 1.0, tail_silence_s: float = 3600) -> None:
        self.samples = np.concatenate([read_wav(p) for p in paths]) if paths else np.zeros(0)
        self.speed = speed
        self.tail_frames = int(tail_silence_s * 1000 / FRAME_MS)
        self.closed = False

    async def frames(self) -> AsyncIterator[Int16]:
        silent = np.zeros(FRAME_SAMPLES, dtype=np.int16)
        chunks = frames(self.samples.astype(np.int16)) if len(self.samples) else []
        for chunk in [*chunks, *([silent] * self.tail_frames)]:
            if self.closed:
                return
            await asyncio.sleep(FRAME_MS / 1000 / self.speed)
            yield chunk

    def close(self) -> None:
        self.closed = True


def refresh_devices() -> None:
    """Make PortAudio look again. It lists the devices once, so a microphone that was plugged back
    in stays invisible until then. Closes every open stream: only call it while nothing plays."""
    import sounddevice as sd

    sd._terminate()
    sd._initialize()


def list_devices() -> dict[str, list[dict[str, object]]]:
    """Input and output devices as ``{id, name, default}``; ``id`` is "name, host API"."""
    import sounddevice as sd

    hostapis = sd.query_hostapis()
    default_in, default_out = sd.default.device
    result: dict[str, list[dict[str, object]]] = {"input": [], "output": []}
    for index, device in enumerate(sd.query_devices()):
        api = hostapis[device["hostapi"]]["name"]
        entry = {"id": f"{device['name']}, {api}", "name": device["name"]}
        if device["max_input_channels"] > 0:
            result["input"].append({**entry, "default": index == default_in})
        if device["max_output_channels"] > 0:
            result["output"].append({**entry, "default": index == default_out})
    return result
