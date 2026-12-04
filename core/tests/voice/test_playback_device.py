"""``SoundDevicePlayer`` against a fake ``sounddevice`` that checks what the real one requires
of the callbacks (no audio device needed)."""

from __future__ import annotations

import sys
import threading
import types
from typing import Any, ClassVar

import numpy as np
import pytest

from voice.playback import SoundDevicePlayer


class CallbackStop(Exception):  # noqa: N818 - mirrors sounddevice.CallbackStop
    pass


class FakeOutputStream:
    """Plays on a thread like PortAudio: calls ``callback`` until it raises CallbackStop, then
    ``finished_callback``, whose return value must be None (CFFI ``void``)."""

    returned: ClassVar[list[Any]] = []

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


async def test_finished_callback_returns_none(fake_sounddevice: None) -> None:
    player = SoundDevicePlayer()
    levels: list[float] = []
    audio = np.zeros(24_000 // 4, dtype=np.float32)  # 0.25 s
    assert await player.play(audio, 24_000, levels.append) is True
    assert FakeOutputStream.returned == [None], "sounddevice's finished_callback must return None"
    assert levels, "levels were reported while playing"
