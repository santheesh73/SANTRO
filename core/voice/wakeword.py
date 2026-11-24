"""openWakeWord on onnxruntime: melspectrogram → speech embedding → wake-word classifier.

This is the same streaming feature pipeline as ``openwakeword.utils.AudioFeatures`` (80 ms
chunks, 76-frame mel windows, 16 embeddings per prediction, first 5 predictions ignored),
without the package's tflite/scikit-learn/requests dependencies.

Models: ``SANTRO_HOME/wakeword/hey_santro.onnx`` once trained (P8); until then the pre-trained
``hey_jarvis`` model, with a warning. Feature and fallback models are fetched by
``python -m voice setup`` into the voice model folder.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import numpy.typing as npt
import structlog

from voice.audio import Int16

log = structlog.get_logger(__name__)

CHUNK = 1280  # 80 ms
MEL_CONTEXT = 160 * 3
MEL_WINDOW = 76
MEL_STEP = 8
FEATURE_HISTORY = 120
WARMUP_PREDICTIONS = 5

MELSPEC = "melspectrogram.onnx"
EMBEDDING = "embedding_model.onnx"
FALLBACK = "hey_jarvis_v0.1.onnx"
OWW_RELEASE = "https://github.com/dscripka/openWakeWord/releases/download/v0.5.1/"


@dataclass(frozen=True, slots=True)
class WakeWordFiles:
    melspec: Path
    embedding: Path
    model: Path
    name: str
    fallback: bool


def resolve_models(model_dir: Path, wakeword_dir: Path, wakeword: str) -> WakeWordFiles:
    """Pick the trained wake word if present, else the ``hey_jarvis`` fallback."""
    feature_dir = model_dir / "openwakeword"
    trained = wakeword_dir / f"{wakeword}.onnx"
    model, fallback = (trained, False) if trained.exists() else (feature_dir / FALLBACK, True)
    files = WakeWordFiles(
        melspec=feature_dir / MELSPEC,
        embedding=feature_dir / EMBEDDING,
        model=model,
        name="hey_jarvis" if fallback else wakeword,
        fallback=fallback,
    )
    missing = [p for p in (files.melspec, files.embedding, files.model) if not p.exists()]
    if missing:
        raise FileNotFoundError(
            "Wake-word models missing (" + ", ".join(p.name for p in missing) + "). "
            "Run `uv run python -m voice setup`."
        )
    return files


def sensitivity_to_threshold(sensitivity: float) -> float:
    """Settings sensitivity 0..1 (higher = triggers more easily) → score threshold 0.8..0.2."""
    return round(0.8 - 0.6 * min(1.0, max(0.0, sensitivity)), 3)


def _session(path: Path) -> object:
    import onnxruntime as ort

    options = ort.SessionOptions()
    options.inter_op_num_threads = 1
    options.intra_op_num_threads = 1
    options.log_severity_level = 3
    return ort.InferenceSession(str(path), sess_options=options, providers=["CPUExecutionProvider"])


class FeaturePipeline:
    """openWakeWord's shared front end: audio → melspectrogram → 96-d speech embeddings.

    Used by the live detector and by wake-word training (``voice.training``), so a trained model
    sees exactly the features it will get at runtime.
    """

    def __init__(self, melspec: Path, embedding: Path) -> None:
        self._mel: object = _session(melspec)
        self._emb: object = _session(embedding)

    def melspectrogram(self, samples: Int16) -> npt.NDArray[np.float32]:
        x = samples.astype(np.float32)[None, :]
        out = self._mel.run(None, {"input": x})  # type: ignore[attr-defined]
        return np.asarray(np.squeeze(out[0]) / 10 + 2, dtype=np.float32)

    def embed(self, windows: npt.NDArray[np.float32]) -> npt.NDArray[np.float32]:
        out = self._emb.run(None, {"input_1": windows})  # type: ignore[attr-defined]
        return np.asarray(out[0], dtype=np.float32).reshape(len(windows), -1)

    def embeddings(self, samples: Int16) -> npt.NDArray[np.float32]:
        """All embeddings of a clip (one per 80 ms once 76 mel frames are available)."""
        spec = self.melspectrogram(samples)
        windows = [
            spec[i : i + MEL_WINDOW]
            for i in range(0, spec.shape[0], MEL_STEP)
            if spec[i : i + MEL_WINDOW].shape[0] == MEL_WINDOW
        ]
        if not windows:
            return np.zeros((0, 96), dtype=np.float32)
        return self.embed(np.asarray(windows, dtype=np.float32)[..., None])


class WakeWordDetector:
    """Feed int16 audio of any length; returns the best wake score of the chunks it completed."""

    def __init__(self, files: WakeWordFiles, threshold: float = 0.5) -> None:
        self.files = files
        self.name = files.name
        self.threshold = threshold
        self.features = FeaturePipeline(files.melspec, files.embedding)
        self._model: object = _session(files.model)
        inputs = self._model.get_inputs()  # type: ignore[attr-defined]
        self._model_input = inputs[0].name
        self._n_features = int(inputs[0].shape[1])
        if files.fallback:
            log.warning(
                "wakeword.fallback",
                model=files.model.name,
                hint="Say 'hey jarvis' until hey_santro.onnx is trained (P8).",
            )
        rng = np.random.default_rng(0)
        self._warm_features = self.features.embeddings(
            rng.integers(-1000, 1000, 16000 * 4).astype(np.int16)
        )
        self.reset()

    # -- streaming ---------------------------------------------------------------------

    def window(self) -> npt.NDArray[np.float32]:
        """The embeddings the last score was computed from (used for hard-negative mining)."""
        return np.asarray(self._features[-self._n_features :], dtype=np.float32)

    def reset(self) -> None:
        self._raw: deque[int] = deque(maxlen=16000 * 10)
        self._pending = np.empty(0, dtype=np.int16)
        self._mel_buffer = np.ones((MEL_WINDOW, 32), dtype=np.float32)
        self._features = self._warm_features.copy()
        self._predictions = 0

    def _chunk(self, chunk: Int16) -> float:
        self._raw.extend(chunk.tolist())
        recent = np.fromiter(self._raw, dtype=np.int16)[-(CHUNK + MEL_CONTEXT) :]
        self._mel_buffer = np.vstack((self._mel_buffer, self.features.melspectrogram(recent)))[
            -970:
        ]
        window = self._mel_buffer[-MEL_WINDOW:][None, :, :, None]
        self._features = np.vstack((self._features, self.features.embed(window)))[-FEATURE_HISTORY:]
        features = self._features[-self._n_features :][None, :, :].astype(np.float32)
        score = float(
            np.asarray(self._model.run(None, {self._model_input: features})[0]).reshape(-1)[0]  # type: ignore[attr-defined]
        )
        self._predictions += 1
        return score if self._predictions > WARMUP_PREDICTIONS else 0.0

    def __call__(self, samples: Int16) -> float:
        data = np.concatenate((self._pending, samples.astype(np.int16)))
        best = 0.0
        while len(data) >= CHUNK:
            best = max(best, self._chunk(data[:CHUNK]))
            data = data[CHUNK:]
        self._pending = data
        return best

    def detected(self, samples: Int16) -> bool:
        return self(samples) >= self.threshold
