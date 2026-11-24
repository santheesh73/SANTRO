"""Decode any audio file (wav, mp3, m4a, flac, …) to 16 kHz mono int16 with PyAV."""

from __future__ import annotations

import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any, cast

import numpy as np

from voice.audio import SAMPLE_RATE, Int16

AUDIO_SUFFIXES = frozenset({".wav", ".mp3", ".m4a", ".flac", ".ogg", ".opus", ".aac", ".webm"})


def decode(path: Path) -> Int16:
    import av

    chunks: list[Int16] = []
    with av.open(str(path)) as container:
        stream = next((s for s in container.streams if s.type == "audio"), None)
        if stream is None:
            return np.zeros(0, dtype=np.int16)
        resampler = av.AudioResampler(format="s16", layout="mono", rate=SAMPLE_RATE)
        for frame in container.decode(stream):
            for out in resampler.resample(cast(Any, frame)):
                chunks.append(out.to_ndarray().reshape(-1).astype(np.int16))
        for out in resampler.resample(None):
            chunks.append(out.to_ndarray().reshape(-1).astype(np.int16))
    return np.concatenate(chunks) if chunks else np.zeros(0, dtype=np.int16)


def audio_files(folder: Path) -> list[Path]:
    return sorted(p for p in folder.rglob("*") if p.suffix.lower() in AUDIO_SUFFIXES)


def iter_audio(folder: Path) -> Iterator[tuple[Path, Int16]]:
    for path in audio_files(folder):
        try:
            audio = decode(path)
        except Exception as exc:  # unreadable file: skip it, but say so
            print(f"  skipped {path.name}: {type(exc).__name__}", file=sys.stderr)
            continue
        yield path, audio
