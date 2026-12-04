"""Barge-in state machine: echo grace, threshold, reaction time (< 150 ms with the player stop)."""

from __future__ import annotations

import asyncio

import numpy as np
import pytest

from tests.voice.conftest import fixture
from voice.audio import FRAME_MS, frames, read_wav
from voice.bargein import BargeInDetector, Phase
from voice.playback import BLOCK_MS, FakePlayer
from voice.vad import SileroVAD

ONSETS = {"command": 1027, "other_speech": 691, "hey_jarvis": 846}


def feed(detector: BargeInDetector, probs: list[float], start_ms: int = 0) -> int | None:
    for i, prob in enumerate(probs):
        now = start_ms + (i + 1) * FRAME_MS
        if detector.update(prob, now):
            return now
    return None


def test_needs_consecutive_loud_frames() -> None:
    detector = BargeInDetector(threshold=0.85, min_ms=96, grace_ms=0)
    detector.start_playback(0)
    assert feed(detector, [0.9, 0.9, 0.5, 0.9, 0.9]) is None, "a dip resets the run"
    assert feed(detector, [0.9], start_ms=160) == 192
    assert detector.phase is Phase.TRIGGERED and detector.reaction_ms == 96
    assert feed(detector, [0.99] * 5, start_ms=200) is None, "fires once per playback"


def test_echo_grace_window() -> None:
    detector = BargeInDetector(threshold=0.85, min_ms=96, grace_ms=300)
    detector.start_playback(1000)
    assert feed(detector, [0.99] * 8, start_ms=1000) is None, "speaker onset ignored"
    assert detector.phase is Phase.GRACE
    assert feed(detector, [0.99] * 3, start_ms=1300) == 1396


def test_off_when_disabled_or_not_playing() -> None:
    assert feed(BargeInDetector(grace_ms=0), [0.99] * 10) is None, "not playing"
    detector = BargeInDetector(grace_ms=0, enabled=False)
    detector.start_playback(0)
    assert feed(detector, [0.99] * 10) is None
    detector = BargeInDetector(grace_ms=0)
    detector.start_playback(0)
    detector.stop_playback()
    assert feed(detector, [0.99] * 10) is None


def test_quiet_echo_below_threshold_never_fires() -> None:
    detector = BargeInDetector(grace_ms=0)
    detector.start_playback(0)
    assert feed(detector, [0.6, 0.7, 0.8, 0.84] * 50) is None


@pytest.mark.parametrize("name", sorted(ONSETS))
def test_reaction_to_real_speech_is_under_150ms(name: str) -> None:
    vad, detector = SileroVAD(), BargeInDetector()
    detector.start_playback(0)
    triggered = None
    for i, frame in enumerate(frames(read_wav(fixture(name)))):
        if detector.update(vad(frame), (i + 1) * FRAME_MS):
            triggered = (i + 1) * FRAME_MS
            break
    assert triggered is not None
    delay = triggered - ONSETS[name] + BLOCK_MS  # + one player block until silence
    assert delay < 150, f"{name}: {delay} ms from speech onset to silence"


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
