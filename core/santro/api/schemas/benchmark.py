"""Contract §9: ``~/.santro/benchmark.json`` (written by Codex's ``scripts/benchmark.py``)."""

from __future__ import annotations

from pydantic import ConfigDict, Field

from santro.api.schemas.common import ContractModel, UtcDatetime
from santro.api.schemas.models import Profile


class GpuInfo(ContractModel):
    model_config = ConfigDict(extra="ignore")

    name: str
    vram_gb: float = Field(ge=0)
    vendor: str  # "nvidia" | "amd" | "intel" | "apple" | …


class Benchmark(ContractModel):
    # Tolerate extra diagnostic keys so the benchmark script can add fields without breaking core.
    model_config = ConfigDict(extra="ignore")

    created_at: UtcDatetime
    os: str
    os_version: str
    cpu: str
    cpu_cores: int = Field(ge=1)
    ram_gb: float = Field(ge=0)
    gpu: GpuInfo | None
    ollama_installed: bool
    ollama_tokens_per_s: float | None = None
    recommended_profile: Profile
