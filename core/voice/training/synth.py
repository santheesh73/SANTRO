"""Speech synthesis for training data: Piper voices (many speakers, speeds and styles)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

import numpy as np
import numpy.typing as npt

from voice.audio import SAMPLE_RATE, resample

Float = npt.NDArray[np.float32]

# Multi-speaker sets give most of the variety (904 + 109 + 24 speakers, incl. non-native
# accents in L2-ARCTIC); single voices add clean UK/US references.
FULL_VOICES = (
    "en_US-libritts_r-medium",
    "en_GB-vctk-medium",
    "en_US-l2arctic-medium",
    "en_GB-semaine-medium",
    "en_GB-alan-medium",
    "en_GB-jenny_dioco-medium",
    "en_GB-northern_english_male-medium",
    "en_US-lessac-medium",
    "en_US-amy-medium",
)
SMOKE_VOICES = ("en_US-lessac-low",)


class Synth(Protocol):
    """Anything that can say a phrase with some variation, returning 16 kHz float audio."""

    def say(self, text: str, rng: np.random.Generator) -> Float: ...

    @property
    def variety(self) -> int:
        """How many distinct voices/speakers it can produce."""


@dataclass
class _Voice:
    name: str
    voice: Any
    speakers: int


class PiperBank:
    """Several Piper voices; each call picks a voice, speaker, speed and noise at random."""

    def __init__(self, voices: list[_Voice]) -> None:
        if not voices:
            raise ValueError("no Piper voices loaded")
        self.voices = voices

    @classmethod
    def load(
        cls,
        names: tuple[str, ...],
        folder: Path,
        *,
        download: Callable[[str, Path], None] | None = None,
        use_cuda: bool = False,
        log: Callable[[str], object] = print,
    ) -> PiperBank:
        from piper import PiperVoice

        loaded: list[_Voice] = []
        for name in names:
            model = folder / f"{name}.onnx"
            meta = model.with_suffix(".onnx.json")
            try:
                if download is not None and not (model.exists() and meta.exists()):
                    download(name, folder)
                voice = PiperVoice.load(str(model), config_path=str(meta), use_cuda=use_cuda)
            except Exception as exc:  # a voice that's gone from the catalogue: skip it
                log(f"  voice {name}: skipped ({type(exc).__name__}: {exc})")
                continue
            speakers = max(1, int(getattr(voice.config, "num_speakers", 1) or 1))
            loaded.append(_Voice(name, voice, speakers))
            log(f"  voice {name}: {speakers} speaker(s)")
        return cls(loaded)

    @property
    def variety(self) -> int:
        return sum(v.speakers for v in self.voices)

    def say(self, text: str, rng: np.random.Generator) -> Float:
        from piper import SynthesisConfig

        entry = self.voices[int(rng.integers(0, len(self.voices)))]
        config = SynthesisConfig(
            speaker_id=int(rng.integers(0, entry.speakers)) if entry.speakers > 1 else None,
            length_scale=float(rng.uniform(0.75, 1.35)),  # fast … slow
            noise_scale=float(rng.uniform(0.4, 0.9)),
            noise_w_scale=float(rng.uniform(0.5, 1.0)),
        )
        chunks = list(entry.voice.synthesize(text, syn_config=config))
        if not chunks:
            return np.zeros(0, dtype=np.float32)
        audio = np.concatenate([c.audio_float_array for c in chunks]).astype(np.float32)
        return resample(audio, int(chunks[0].sample_rate), SAMPLE_RATE)


def download_piper_voice(name: str, folder: Path) -> None:
    """Fetch ``name``.onnx and .onnx.json from the Piper voice catalogue (Hugging Face)."""
    from voice.models import _download, piper_url

    for suffix in (".onnx", ".onnx.json"):
        target = folder / f"{name}{suffix}"
        if not target.exists():
            _download(piper_url(name, suffix), target, lambda _line: None)
