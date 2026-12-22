"""``scripts/benchmark.py`` writes a contract §9 ``benchmark.json`` the core accepts."""

from __future__ import annotations

from pathlib import Path

import pytest

from santro.api.schemas import Benchmark
from tests.contract.harness import load_script


@pytest.mark.parametrize(
    ("gpu", "ram", "profile"),
    [
        ({"vendor": "nvidia", "vram_gb": 12}, 32, "turbo"),
        ({"vendor": "nvidia", "vram_gb": 8}, 16, "turbo"),
        ({"vendor": "nvidia", "vram_gb": 6}, 16, "balanced"),
        ({"vendor": "nvidia", "vram_gb": 2}, 16, "lite"),
        ({"vendor": "apple", "vram_gb": 0}, 16, "balanced"),
        ({"vendor": "apple", "vram_gb": 0}, 8, "lite"),
        (None, 64, "lite"),
    ],
)
def test_profile_rule(gpu: dict[str, object] | None, ram: float, profile: str) -> None:
    assert load_script("benchmark").recommend(gpu, ram) == profile


def test_writes_a_valid_benchmark(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SANTRO_HOME", str(tmp_path))
    assert load_script("benchmark").main(["--no-models"]) == 0
    written = Benchmark.model_validate_json((tmp_path / "benchmark.json").read_text())
    assert written.recommended_profile in ("turbo", "balanced", "lite")
    assert written.ollama_tokens_per_s is None


def test_dry_run_writes_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SANTRO_HOME", str(tmp_path))
    assert load_script("benchmark").main(["--dry-run", "--no-models"]) == 0
    assert not (tmp_path / "benchmark.json").exists()


def test_profile_models_match_the_core(tmp_path: Path) -> None:
    from santro.config.profiles import PROFILE_MODELS as CORE

    script = load_script("benchmark")
    for profile, models in script.PROFILE_MODELS.items():
        core = CORE[profile]
        assert models == {"main": core.main, "router": core.router, "embed": core.embed}, profile


@pytest.mark.parametrize(
    ("toml", "bench", "expected"),
    [
        ("", None, ("lite", ["qwen3:4b-instruct", "nomic-embed-text"])),
        ("", "balanced", ("balanced", ["qwen3:8b", "qwen3:1.7b", "bge-m3"])),
        ('profile = "turbo"\n', "lite", ("turbo", ["qwen3:14b", "qwen3:1.7b", "bge-m3"])),
        (
            'profile = "balanced"\n[models]\nmain = "llama3.1:8b"\nrouter = "rules"\n',
            None,
            ("balanced", ["llama3.1:8b", "bge-m3"]),
        ),
        ("not toml [", "turbo", ("turbo", ["qwen3:14b", "qwen3:1.7b", "bge-m3"])),
    ],
)
def test_models_to_pull_follow_the_core_order(
    tmp_path: Path, toml: str, bench: str | None, expected: tuple[str, list[str]]
) -> None:
    (tmp_path / "santro.toml").write_text(toml)
    if bench:
        (tmp_path / "benchmark.json").write_text(f'{{"recommended_profile": "{bench}"}}')
    assert load_script("benchmark").models_to_pull(tmp_path) == expected


def test_models_flag_prints_one_per_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("SANTRO_HOME", str(tmp_path))
    assert load_script("benchmark").main(["--models"]) == 0
    assert capsys.readouterr().out.splitlines() == ["qwen3:4b-instruct", "nomic-embed-text"]
    assert not (tmp_path / "benchmark.json").exists()
