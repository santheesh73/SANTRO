"""Voice tests. They need the ``voice`` extra; model-backed tests also need downloaded models.

* ``SANTRO_VOICE_TEST_MODELS``: a voice model folder (``openwakeword/``, ``whisper/``), e.g.
  ``~/.santro/models/voice`` after ``python -m voice setup``.
* ``SANTRO_REQUIRE_VOICE_MODELS=1`` (CI): a missing model fails the test instead of skipping it.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

pytest.importorskip("numpy")
pytest.importorskip("onnxruntime")
pytest.importorskip("zmq")

FIXTURES = Path(__file__).parent / "fixtures"


def fixture(name: str) -> Path:
    return FIXTURES / f"{name}.wav"


def _require(what: str) -> None:
    if os.environ.get("SANTRO_REQUIRE_VOICE_MODELS") == "1":
        pytest.fail(f"{what} missing but SANTRO_REQUIRE_VOICE_MODELS=1")
    pytest.skip(f"{what} not downloaded (set SANTRO_VOICE_TEST_MODELS)")


@pytest.fixture(scope="session")
def voice_models() -> Path:
    raw = os.environ.get("SANTRO_VOICE_TEST_MODELS")
    if not raw:
        _require("voice models")
    return Path(raw).expanduser()


@pytest.fixture(scope="session")
def wake_models(voice_models: Path) -> Path:
    if not (voice_models / "openwakeword" / "hey_jarvis_v0.1.onnx").exists():
        _require("openWakeWord models")
    return voice_models


@pytest.fixture(scope="session")
def whisper_models(voice_models: Path) -> Path:
    if not (voice_models / "whisper").is_dir():
        _require("faster-whisper model")
    return voice_models
