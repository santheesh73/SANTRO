"""``python -m voice mic``: the verdicts, on synthetic audio (no microphone needed)."""

from __future__ import annotations

import numpy as np

from tests.voice.conftest import fixture
from voice.audio import FRAME_SAMPLES, frames, read_wav
from voice.mictest import NO_AUDIO, NO_SPEECH, SILENT, TOO_QUIET, analyse
from voice.vad import SileroVAD


def test_silence_is_called_out() -> None:
    report = analyse(frames(np.zeros(FRAME_SAMPLES * 20, dtype=np.int16)), SileroVAD())
    assert (report.ok, report.verdict) == (False, SILENT)
    assert "Let desktop apps access your microphone" in report.verdict


def test_very_quiet_audio() -> None:
    quiet = (read_wav(fixture("command")) // 400).astype(np.int16)
    report = analyse(frames(quiet), SileroVAD())
    assert (report.ok, report.verdict) == (False, TOO_QUIET)
    assert report.peak_dbfs < -45


def test_noise_without_speech() -> None:
    noise = np.random.default_rng(1).normal(0, 2000, FRAME_SAMPLES * 30).astype(np.int16)
    report = analyse(frames(noise), lambda _frame: 0.0)
    assert (report.ok, report.verdict) == (False, NO_SPEECH)


def test_speech_is_heard() -> None:
    report = analyse(frames(read_wav(fixture("command"))), SileroVAD())
    assert report.ok and report.speech_ms > 300
    assert report.verdict.startswith("Santro hears you")


def test_nothing_recorded() -> None:
    assert analyse([], SileroVAD()).verdict == NO_AUDIO
