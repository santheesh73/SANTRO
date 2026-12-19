"""Speech-to-text with faster-whisper (CTranslate2). Models are loaded from the local voice model
folder only (``local_files_only``): nothing is downloaded at runtime."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Protocol

import structlog

from voice.audio import Float32

log = structlog.get_logger(__name__)


class Transcriber(Protocol):
    def transcribe(self, audio: Float32, *, partial: bool = False) -> str: ...

    def close(self) -> None: ...


def whisper_root(model_dir: Path) -> Path:
    return model_dir / "whisper"


class WhisperSTT:
    def __init__(
        self,
        model: str,
        *,
        model_dir: Path,
        device: str = "cpu",
        compute_type: str = "int8",
        language: str | None = None,
        initial_prompt: str | None = None,
    ) -> None:
        from faster_whisper import WhisperModel

        self.language = language
        self.initial_prompt = initial_prompt
        root = str(whisper_root(model_dir))
        started = time.perf_counter()
        try:
            self._model = WhisperModel(
                model,
                device=device,
                compute_type=compute_type,
                download_root=root,
                local_files_only=True,
            )
        except (RuntimeError, ValueError) as exc:
            if device == "cpu":
                raise
            # No CUDA (or no float16 support): the CPU with int8 always works.
            log.warning("stt.cpu_fallback", device=device, error=str(exc)[:200])
            self._model = WhisperModel(
                model, device="cpu", compute_type="int8", download_root=root, local_files_only=True
            )
        log.info("stt.loaded", model=model, ms=round((time.perf_counter() - started) * 1000))

    def close(self) -> None:
        """Free the CTranslate2 model now. Left to interpreter shutdown, its OpenMP threads can
        deadlock the exit on Windows."""
        import gc

        self._model = None
        gc.collect()

    def transcribe(self, audio: Float32, *, partial: bool = False) -> str:
        if self._model is None:
            raise RuntimeError("the speech-to-text model was closed")
        segments, _info = self._model.transcribe(
            audio,
            language=self.language,
            beam_size=1 if partial else 3,
            vad_filter=False,
            without_timestamps=True,
            condition_on_previous_text=False,
            temperature=0.0,
            initial_prompt=self.initial_prompt,
        )
        return " ".join(segment.text.strip() for segment in segments).strip()


class FakeSTT:
    """Deterministic transcriber for tests and ``--fake`` mode: returns the scripted texts."""

    def __init__(self, finals: list[str] | None = None, partial: str = "…") -> None:
        self.finals = list(finals or [])
        self.partial = partial
        self.calls: list[tuple[int, bool]] = []

    def close(self) -> None:
        self.finals.clear()

    def transcribe(self, audio: Float32, *, partial: bool = False) -> str:
        self.calls.append((len(audio), partial))
        if partial:
            return self.partial
        return self.finals.pop(0) if self.finals else ""
