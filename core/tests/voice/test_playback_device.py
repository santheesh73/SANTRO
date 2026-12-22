"""``SoundDevicePlayer`` against a fake ``sounddevice`` that checks what the real one requires
of the callbacks (no audio device needed)."""

from __future__ import annotations

import asyncio
import sys
import threading
import types
from typing import Any, ClassVar

import numpy as np
import pytest

from voice.playback import BLOCK_MS, DUCKED_GAIN, FakePlayer, SoundDevicePlayer


class CallbackStop(Exception):  # noqa: N818 - mirrors sounddevice.CallbackStop
    pass


class FakeOutputStream:
    """Plays on a thread like PortAudio: calls ``callback`` until it raises CallbackStop, then
    ``finished_callback``, whose return value must be None (CFFI ``void``)."""

    returned: ClassVar[list[Any]] = []
    played: ClassVar[list[np.ndarray]] = []

    def __init__(self, **kwargs: Any) -> None:
        self.callback = kwargs["callback"]
        self.finished = kwargs["finished_callback"]
        self.block = kwargs["blocksize"]
        self.thread: threading.Thread | None = None

    def __enter__(self) -> FakeOutputStream:
        def run() -> None:
            out = np.zeros((self.block, 1), dtype=np.float32)
            try:
                while True:
                    self.callback(out, self.block, None, None)
                    FakeOutputStream.played.append(out[:, 0].copy())
            except CallbackStop:
                pass
            FakeOutputStream.returned.append(self.finished())

        self.thread = threading.Thread(target=run, daemon=True)
        self.thread.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        # Like closing a real stream: wait for the audio thread to finish (it records the
        # finished_callback's return value just after the callback has woken ``play``).
        if self.thread is not None:
            self.thread.join(timeout=5)


@pytest.fixture
def fake_sounddevice(monkeypatch: pytest.MonkeyPatch) -> None:
    module = types.ModuleType("sounddevice")
    module.CallbackStop = CallbackStop  # type: ignore[attr-defined]
    module.OutputStream = FakeOutputStream  # type: ignore[attr-defined]
    module.check_output_settings = lambda **_kwargs: None  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "sounddevice", module)
    FakeOutputStream.returned = []
    FakeOutputStream.played = []


async def test_finished_callback_returns_none(fake_sounddevice: None) -> None:
    player = SoundDevicePlayer()
    levels: list[float] = []
    audio = np.zeros(24_000 // 4, dtype=np.float32)  # 0.25 s
    assert await player.play(audio, 24_000, levels.append) is True
    assert FakeOutputStream.returned == [None], "sounddevice's finished_callback must return None"
    assert levels, "levels were reported while playing"


async def test_ducking_fades_instead_of_jumping(fake_sounddevice: None) -> None:
    player = SoundDevicePlayer()
    audio = np.ones(24_000 // 4, dtype=np.float32)

    def on_level(_level: float) -> None:
        pass

    player.duck(True)
    await player.play(audio, 24_000, on_level)
    assert np.allclose(FakeOutputStream.played[1], DUCKED_GAIN), "a ducked reply is quiet"
    player.duck(False)
    FakeOutputStream.played = []
    await player.play(audio, 24_000, on_level)
    assert np.allclose(FakeOutputStream.played[1], 1.0), "the next one is at full volume"


async def test_player_stops_within_one_block() -> None:
    player = FakePlayer(speed=1.0)
    audio = np.zeros(16000 * 2, dtype=np.float32)
    task = asyncio.create_task(player.play(audio, 16000))
    await asyncio.sleep(0.2)
    player.stop()
    started = asyncio.get_running_loop().time()
    assert await task is False
    assert (asyncio.get_running_loop().time() - started) * 1000 <= BLOCK_MS + 15
    assert 100 <= player.stopped_at[0] <= 400
