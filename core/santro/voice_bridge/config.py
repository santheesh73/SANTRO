"""Settings + hardware profile → the voice process configuration (contract §10)."""

from __future__ import annotations

from typing import Literal

from santro.api.schemas import Settings
from santro.config.paths import SantroPaths
from voice.ipc import ModeVoice, VoiceConfig

# faster-whisper device/compute per profile (contract §10).
STT_RUNTIME = {
    "turbo": ("auto", "float16"),
    "balanced": ("auto", "int8"),
    "lite": ("cpu", "int8"),
}


def voice_config(
    settings: Settings, paths: SantroPaths, *, mode: ModeVoice | None = None
) -> VoiceConfig:
    """``mode`` is the active voice mode resolved by the core (``ModeManager.voice()``)."""
    device, compute = STT_RUNTIME[settings.profile]
    engine: Literal["kokoro", "piper"] = "piper" if settings.models.tts == "piper" else "kokoro"
    return VoiceConfig(
        profile=settings.profile,
        wakeword=settings.voice.wakeword,
        sensitivity=settings.voice.sensitivity,
        barge_in=settings.voice.barge_in,
        ptt_only=settings.voice.ptt_only,
        stt_model=settings.models.stt,
        stt_device=device,  # type: ignore[arg-type]
        stt_compute=compute,
        tts_engine=engine,
        tts_voice=settings.models.tts_voice,
        mode=mode,
        input_device=settings.voice.input_device,
        output_device=settings.voice.output_device,
        model_dir=str(paths.voice_models),
        wakeword_dir=str(paths.wakeword),
    )
