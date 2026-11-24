"""Silero VAD (MIT, model vendored in ``voice/models``) on onnxruntime, plus a segmenter that
turns per-frame speech probabilities into utterance start/end events."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Protocol

import numpy as np

from voice.audio import FRAME_MS, FRAME_SAMPLES, SAMPLE_RATE, Int16

MODEL_PATH = Path(__file__).parent / "models" / "silero_vad.onnx"
CONTEXT_SAMPLES = 64


class SpeechDetector(Protocol):
    def __call__(self, frame: Int16) -> float: ...

    def reset(self) -> None: ...


class SileroVAD:
    """Speech probability (0..1) of each 512-sample frame, keeping the model's recurrent state."""

    def __init__(self, model_path: Path = MODEL_PATH) -> None:
        import onnxruntime as ort

        options = ort.SessionOptions()
        options.inter_op_num_threads = 1
        options.intra_op_num_threads = 1
        options.log_severity_level = 3
        self._session = ort.InferenceSession(
            str(model_path), sess_options=options, providers=["CPUExecutionProvider"]
        )
        self._sr = np.array(SAMPLE_RATE, dtype=np.int64)
        self.reset()

    def reset(self) -> None:
        self._state = np.zeros((2, 1, 128), dtype=np.float32)
        self._context = np.zeros((1, CONTEXT_SAMPLES), dtype=np.float32)

    def __call__(self, frame: Int16) -> float:
        if len(frame) != FRAME_SAMPLES:
            raise ValueError(f"VAD frames must be {FRAME_SAMPLES} samples")
        chunk = (frame.astype(np.float32) / 32768.0)[None, :]
        window = np.concatenate([self._context, chunk], axis=1)
        out, self._state = self._session.run(
            None, {"input": window, "state": self._state, "sr": self._sr}
        )
        self._context = window[:, -CONTEXT_SAMPLES:]
        return float(out.reshape(-1)[0])


class VadEvent(Enum):
    START = "start"
    END = "end"


@dataclass
class Segmenter:
    """Hysteresis on speech probabilities.

    * ``START`` after ``min_speech_ms`` of frames ≥ ``threshold``.
    * ``END`` after ``min_silence_ms`` of frames < ``threshold - 0.15`` once speaking.
    """

    threshold: float = 0.5
    min_speech_ms: int = 96
    min_silence_ms: int = 700
    speaking: bool = False
    _above: int = field(default=0, init=False)
    _below: int = field(default=0, init=False)

    def reset(self) -> None:
        self.speaking = False
        self._above = self._below = 0

    def update(self, prob: float) -> VadEvent | None:
        if not self.speaking:
            self._above = self._above + 1 if prob >= self.threshold else 0
            if self._above * FRAME_MS >= self.min_speech_ms:
                self.speaking, self._below = True, 0
                return VadEvent.START
            return None
        self._below = self._below + 1 if prob < self.threshold - 0.15 else 0
        if self._below * FRAME_MS >= self.min_silence_ms:
            self.speaking, self._above = False, 0
            return VadEvent.END
        return None
