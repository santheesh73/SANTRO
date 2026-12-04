"""openWakeWord on onnxruntime with the pre-trained ``hey_jarvis`` model."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.voice.conftest import fixture
from voice.audio import FRAME_MS, frames, read_wav
from voice.wakeword import (
    FALLBACK,
    WakeWordDetector,
    resolve_models,
    sensitivity_to_threshold,
)


@pytest.fixture(scope="module")
def detector(wake_models: Path, tmp_path_factory: pytest.TempPathFactory) -> WakeWordDetector:
    files = resolve_models(wake_models, tmp_path_factory.mktemp("no_trained"), "hey_santro")
    assert files.fallback and files.name == "hey_jarvis"
    return WakeWordDetector(files, threshold=0.5)


def scores(detector: WakeWordDetector, name: str) -> list[float]:
    detector.reset()
    return [detector(frame) for frame in frames(read_wav(fixture(name)))]


def test_wake_phrase_triggers(detector: WakeWordDetector) -> None:
    result = scores(detector, "hey_jarvis")
    best = max(result)
    assert best >= 0.5, best
    at_ms = result.index(best) * FRAME_MS
    assert 1300 <= at_ms <= 2400, "fires just after 'jarvis' ends (speech ends at 1533 ms)"


@pytest.mark.parametrize("name", ["command", "other_speech", "noise"])
def test_other_audio_does_not_trigger(detector: WakeWordDetector, name: str) -> None:
    assert max(scores(detector, name)) < 0.5


def test_wake_then_command(detector: WakeWordDetector) -> None:
    hits = [i * FRAME_MS for i, s in enumerate(scores(detector, "wake_then_command")) if s >= 0.5]
    assert hits and hits[0] < 2500 and all(t < 3000 for t in hits), "only the wake phrase fires"


def test_any_chunk_size_gives_the_same_scores(detector: WakeWordDetector) -> None:
    audio = read_wav(fixture("hey_jarvis"))
    detector.reset()
    big = max(detector(audio[i : i + 4000]) for i in range(0, len(audio), 4000))
    assert big == pytest.approx(max(scores(detector, "hey_jarvis")), abs=0.05)


def test_trained_model_is_preferred(wake_models: Path, tmp_path: Path) -> None:
    trained = tmp_path / "hey_santro.onnx"
    trained.write_bytes((wake_models / "openwakeword" / FALLBACK).read_bytes())
    files = resolve_models(wake_models, tmp_path, "hey_santro")
    assert (files.model, files.name, files.fallback) == (trained, "hey_santro", False)


def test_missing_models_explain_setup(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError, match="python -m voice setup"):
        resolve_models(tmp_path, tmp_path, "hey_santro")


def test_sensitivity_mapping() -> None:
    assert sensitivity_to_threshold(0.5) == 0.5
    assert sensitivity_to_threshold(0.0) == 0.8 and sensitivity_to_threshold(1.0) == 0.2
    assert sensitivity_to_threshold(7) == 0.2
