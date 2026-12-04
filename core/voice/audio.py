"""Audio constants and small numpy helpers shared by the engines."""

from __future__ import annotations

import wave
from pathlib import Path

import numpy as np
import numpy.typing as npt

SAMPLE_RATE = 16_000
FRAME_SAMPLES = 512  # 32 ms: Silero VAD's native chunk at 16 kHz
FRAME_MS = FRAME_SAMPLES * 1000 // SAMPLE_RATE

Int16 = npt.NDArray[np.int16]
Float32 = npt.NDArray[np.float32]


def read_wav(path: Path) -> Int16:
    """A 16 kHz mono 16-bit WAV as int16 samples."""
    with wave.open(str(path), "rb") as wav:
        if (wav.getframerate(), wav.getnchannels(), wav.getsampwidth()) != (SAMPLE_RATE, 1, 2):
            raise ValueError(f"{path.name}: need 16 kHz mono 16-bit PCM")
        return np.frombuffer(wav.readframes(wav.getnframes()), dtype=np.int16).copy()


def write_wav(path: Path, samples: Int16, rate: int = SAMPLE_RATE) -> None:
    with wave.open(str(path), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(rate)
        wav.writeframes(samples.astype(np.int16).tobytes())


def frames(samples: Int16, size: int = FRAME_SAMPLES) -> list[Int16]:
    """Split into fixed-size frames, zero-padding the last one."""
    padded = np.pad(samples, (0, (-len(samples)) % size))
    return [padded[i : i + size] for i in range(0, len(padded), size)]


def to_float(samples: Int16) -> Float32:
    return (samples.astype(np.float32) / 32768.0).astype(np.float32)


def to_int16(samples: Float32) -> Int16:
    return (np.clip(samples, -1.0, 1.0) * 32767).astype(np.int16)


def rms_level(samples: Int16 | Float32) -> float:
    """Loudness in 0..1 for the orb (dBFS mapped from -60..0)."""
    if len(samples) == 0:
        return 0.0
    data = samples.astype(np.float32)
    if samples.dtype == np.int16:
        data /= 32768.0
    rms = float(np.sqrt(np.mean(np.square(data))))
    if rms <= 1e-6:
        return 0.0
    db = 20 * np.log10(rms)
    return float(min(1.0, max(0.0, (db + 60) / 60)))


def resample(samples: Float32, source_rate: int, target_rate: int) -> Float32:
    """Linear-interpolation resampling (good enough for speech playback)."""
    if source_rate == target_rate or len(samples) == 0:
        return samples
    duration = len(samples) / source_rate
    target = np.linspace(0, duration, round(duration * target_rate), endpoint=False)
    source = np.arange(len(samples)) / source_rate
    return np.interp(target, source, samples).astype(np.float32)
