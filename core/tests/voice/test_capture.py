"""A microphone that goes away: noticed, reported once, and picked up again."""

from __future__ import annotations

import asyncio
import sys
import types
from collections.abc import AsyncIterator
from typing import Any, ClassVar

import numpy as np
import pytest

from voice import capture, server
from voice.audio import FRAME_SAMPLES, Int16
from voice.capture import MicCapture, MicrophoneLostError
from voice.ipc import Configure, Start, Stop, VoiceConfig
from voice.server import FakeOptions, VoiceServer

FRAME = np.zeros(FRAME_SAMPLES, dtype=np.int16)


class FakeInputStream:
    """Two frames, then nothing: what an unplugged microphone looks like."""

    closed: ClassVar[int] = 0

    def __init__(self, **kwargs: Any) -> None:
        self.callback = kwargs["callback"]

    def start(self) -> None:
        for _ in range(2):
            self.callback(FRAME.reshape(-1, 1), FRAME_SAMPLES, None, None)

    def stop(self) -> None:
        raise RuntimeError("PortAudio: device unavailable")

    def close(self) -> None:
        FakeInputStream.closed += 1


async def test_an_unplugged_microphone_is_noticed(monkeypatch: pytest.MonkeyPatch) -> None:
    module = types.ModuleType("sounddevice")
    module.InputStream = FakeInputStream  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "sounddevice", module)
    monkeypatch.setattr(capture, "SILENT_STREAM_S", 0.05)
    monkeypatch.setattr(FakeInputStream, "closed", 0)
    heard = []
    with pytest.raises(MicrophoneLostError):
        async for frame in MicCapture().frames():
            heard.append(frame)
    assert len(heard) == 2
    assert FakeInputStream.closed == 1, "closed even when PortAudio can't stop it"


class Unplugged:
    async def frames(self) -> AsyncIterator[Int16]:
        yield FRAME
        raise MicrophoneLostError("no sound is coming from it any more")

    def close(self) -> None: ...


class Working:
    def __init__(self) -> None:
        self.listening = asyncio.Event()

    async def frames(self) -> AsyncIterator[Int16]:
        while True:
            self.listening.set()
            yield FRAME
            await asyncio.sleep(0.01)

    def close(self) -> None: ...


async def test_santro_listens_again_when_the_microphone_is_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(server, "MIC_RETRY_S", 0.01)
    token = "s" * 32
    voice = VoiceServer(token, fake=FakeOptions())
    back = Working()
    sources: list[Any] = [Unplugged(), OSError("no device"), Unplugged(), back]
    refreshed: list[int] = []
    events: list[Any] = []

    def open_source(_config: VoiceConfig) -> Any:
        source = sources.pop(0)
        if isinstance(source, Exception):
            raise source
        return source

    monkeypatch.setattr(voice, "_open_source", open_source)
    monkeypatch.setattr(voice, "_refresh_devices", lambda: refreshed.append(1))
    monkeypatch.setattr(voice, "publish", events.append)
    try:
        assert (await voice.handle(Configure(token=token, config=VoiceConfig()))).ok
        assert (await voice.handle(Start(token=token))).ok
        await asyncio.wait_for(back.listening.wait(), 5)
        errors = [e.message for e in events if e.type == "error"]
        assert len(errors) == 1 and "microphone stopped working" in errors[0]
        assert len(refreshed) == 3, "PortAudio looks for devices again before each try"
        assert (await voice.handle(Stop(token=token))).ok
    finally:
        await voice.aclose()
