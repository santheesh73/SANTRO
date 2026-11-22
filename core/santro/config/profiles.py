"""Hardware profiles (contract §9–§10): ``benchmark.json`` → profile → default models."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import structlog
from pydantic import ValidationError

from santro.api.schemas import Benchmark, ModelSettings, Profile

log = structlog.get_logger(__name__)

ROUTER_RULES_ONLY = "rules"
"""``models.router`` value meaning "no router model; fast path + heuristics only" (lite)."""

FALLBACK_PROFILE: Profile = "lite"
"""Used when no ``benchmark.json`` exists: safe on any CPU-only machine."""

PROFILE_MODELS: dict[Profile, ModelSettings] = {
    "turbo": ModelSettings(
        main="qwen3:14b",
        router="qwen3:1.7b",
        embed="bge-m3",
        stt="small",
        tts="kokoro",
        tts_voice="bm_george",
    ),
    "balanced": ModelSettings(
        main="qwen3:8b",
        router="qwen3:1.7b",
        embed="bge-m3",
        stt="small",
        tts="kokoro",
        tts_voice="bm_george",
    ),
    "lite": ModelSettings(
        main="qwen3:4b",
        router=ROUTER_RULES_ONLY,
        embed="nomic-embed-text",
        stt="base",
        tts="piper",
        tts_voice="en_GB-alan-medium",
    ),
}


@dataclass(frozen=True, slots=True)
class SttRuntime:
    """faster-whisper runtime options per profile (§10 parentheses)."""

    device: Literal["cuda", "cpu", "auto"]
    compute_type: Literal["float16", "int8"]


STT_RUNTIME: dict[Profile, SttRuntime] = {
    "turbo": SttRuntime(device="cuda", compute_type="float16"),
    "balanced": SttRuntime(device="auto", compute_type="int8"),
    "lite": SttRuntime(device="cpu", compute_type="int8"),
}

ProfileSource = Literal["explicit", "benchmark", "fallback"]


def recommend_profile(benchmark: Benchmark) -> Profile:
    """Contract §9 rule.

    NVIDIA ≥ 8 GB VRAM → turbo; NVIDIA 4–7 GB or Apple Silicon ≥ 16 GB RAM → balanced; else lite.
    """
    gpu = benchmark.gpu
    if gpu is not None:
        vendor = gpu.vendor.lower()
        if vendor == "nvidia" and gpu.vram_gb >= 8:
            return "turbo"
        if vendor == "nvidia" and gpu.vram_gb >= 4:
            return "balanced"
        if vendor == "apple" and benchmark.ram_gb >= 16:
            return "balanced"
    return "lite"


def load_benchmark(path: Path) -> Benchmark | None:
    """Read ``benchmark.json``; a missing or malformed file yields ``None`` (logged)."""
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    try:
        return Benchmark.model_validate_json(raw)
    except ValidationError as exc:
        log.warning("benchmark.invalid", path=str(path), errors=exc.error_count())
        return None


def resolve_profile(
    explicit: Profile | None, benchmark: Benchmark | None
) -> tuple[Profile, ProfileSource]:
    """Explicit setting, then ``benchmark.recommended_profile``, then :data:`FALLBACK_PROFILE`."""
    if explicit is not None:
        return explicit, "explicit"
    if benchmark is not None:
        return benchmark.recommended_profile, "benchmark"
    return FALLBACK_PROFILE, "fallback"
