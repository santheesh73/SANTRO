"""faster-whisper on a sample utterance (``tiny.en`` keeps CI fast; profiles use small/base)."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.voice.conftest import fixture
from voice.audio import read_wav, to_float
from voice.stt import FakeSTT, WhisperSTT

TEST_MODEL = "tiny.en"


@pytest.fixture(scope="module")
def stt(whisper_models: Path) -> Iterator[WhisperSTT]:
    try:
        model = WhisperSTT(TEST_MODEL, model_dir=whisper_models, device="cpu", compute_type="int8")
    except Exception as exc:  # model folder present but not this size
        pytest.skip(f"{TEST_MODEL} not available: {exc}")
    yield model
    model.close()  # never leave CTranslate2 to interpreter shutdown (hangs on Windows)


def test_transcribes_the_command(stt: WhisperSTT) -> None:
    text = stt.transcribe(to_float(read_wav(fixture("command"))))
    words = text.lower()
    assert "weather" in words and "today" in words, text


def test_partial_on_the_first_half(stt: WhisperSTT) -> None:
    audio = read_wav(fixture("command"))
    partial = stt.transcribe(to_float(audio[: len(audio) // 2]), partial=True)
    assert "what" in partial.lower() or "weather" in partial.lower(), partial


def test_silence_gives_nothing_useful(stt: WhisperSTT) -> None:
    text = stt.transcribe(to_float(read_wav(fixture("noise"))))
    assert len(text.split()) <= 3, text


def test_never_downloads(tmp_path: Path) -> None:
    with pytest.raises(Exception):  # noqa: B017 - faster-whisper raises various errors
        WhisperSTT(TEST_MODEL, model_dir=tmp_path, device="cpu")


def test_fake_stt_scripts_finals() -> None:
    fake = FakeSTT(["hello"], partial="hel")
    import numpy as np

    audio = np.zeros(16000, dtype=np.float32)
    assert fake.transcribe(audio, partial=True) == "hel"
    assert fake.transcribe(audio) == "hello" and fake.transcribe(audio) == ""
