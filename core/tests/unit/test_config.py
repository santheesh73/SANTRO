from __future__ import annotations

import json
import os
import stat
import sys
import tomllib
from pathlib import Path

import pytest
from pydantic import ValidationError

from santro.api.schemas import Benchmark, SettingsPatch
from santro.api.schemas.requests import VoiceSettingsPatch
from santro.config.paths import SantroPaths, get_paths, santro_home
from santro.config.profiles import (
    PROFILE_MODELS,
    ROUTER_RULES_ONLY,
    load_benchmark,
    recommend_profile,
    resolve_profile,
)
from santro.config.settings import (
    CoreEnv,
    SettingsError,
    SettingsStore,
    deep_merge,
    env_overrides,
)
from santro.config.token import ensure_token, read_token, tokens_match, write_token

REPO_ROOT = Path(__file__).resolve().parents[3]


def benchmark(**overrides: object) -> dict[str, object]:
    data: dict[str, object] = {
        "created_at": "2026-11-22T13:20:05Z",
        "os": "windows",
        "os_version": "11",
        "cpu": "AMD Ryzen 7 5800H",
        "cpu_cores": 8,
        "ram_gb": 16,
        "gpu": {"name": "NVIDIA RTX 3060 Laptop", "vram_gb": 6, "vendor": "nvidia"},
        "ollama_installed": True,
        "ollama_tokens_per_s": 38.5,
        "recommended_profile": "balanced",
    }
    data.update(overrides)
    return data


# ----------------------------------------------------------------------------- paths


def test_home_from_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SANTRO_HOME", str(tmp_path / "custom"))
    assert santro_home() == (tmp_path / "custom").resolve()
    monkeypatch.delenv("SANTRO_HOME")
    assert santro_home() == (Path.home() / ".santro").resolve()


def test_ensure_creates_layout(tmp_path: Path) -> None:
    paths = get_paths(tmp_path / "h").ensure()
    for directory in paths.directories():
        assert directory.is_dir()
    assert paths.db == paths.home / "santro.db"
    assert paths.config_file.name == "santro.toml"


# ----------------------------------------------------------------------------- token


def test_token_created_hex_and_private(paths: SantroPaths) -> None:
    token = ensure_token(paths.auth_token)
    assert len(token) == 64 and int(token, 16) >= 0
    assert ensure_token(paths.auth_token) == token, "token is stable across starts"
    if sys.platform != "win32":
        assert stat.S_IMODE(paths.auth_token.stat().st_mode) == 0o600


def test_weak_token_replaced(paths: SantroPaths) -> None:
    write_token(paths.auth_token, "dev-token")
    token = ensure_token(paths.auth_token)
    assert token != "dev-token" and read_token(paths.auth_token) == token


def test_tokens_match() -> None:
    assert tokens_match("abc", "abc")
    assert not tokens_match("abd", "abc")
    assert not tokens_match(None, "abc") and not tokens_match("", "abc")


# ----------------------------------------------------------------------------- profiles


@pytest.mark.parametrize(
    ("gpu", "ram", "expected"),
    [
        ({"name": "RTX 4090", "vram_gb": 24, "vendor": "nvidia"}, 32, "turbo"),
        ({"name": "RTX 3070", "vram_gb": 8, "vendor": "NVIDIA"}, 16, "turbo"),
        ({"name": "RTX 3060", "vram_gb": 6, "vendor": "nvidia"}, 16, "balanced"),
        ({"name": "GTX 1650", "vram_gb": 4, "vendor": "nvidia"}, 8, "balanced"),
        ({"name": "GT 1030", "vram_gb": 2, "vendor": "nvidia"}, 8, "lite"),
        ({"name": "M2 Pro", "vram_gb": 0, "vendor": "apple"}, 16, "balanced"),
        ({"name": "M1", "vram_gb": 0, "vendor": "apple"}, 8, "lite"),
        ({"name": "RX 7900", "vram_gb": 24, "vendor": "amd"}, 32, "lite"),
        (None, 64, "lite"),
    ],
)
def test_recommend_profile(gpu: object, ram: int, expected: str) -> None:
    assert recommend_profile(Benchmark.model_validate(benchmark(gpu=gpu, ram_gb=ram))) == expected


def test_profile_table_matches_contract() -> None:
    assert PROFILE_MODELS["turbo"].main == "qwen3:14b"
    assert PROFILE_MODELS["balanced"].main == "qwen3:8b"
    assert PROFILE_MODELS["lite"].main == "qwen3:4b-instruct"
    assert PROFILE_MODELS["lite"].router == ROUTER_RULES_ONLY
    assert PROFILE_MODELS["lite"].embed == "nomic-embed-text"
    assert {PROFILE_MODELS[p].tts for p in ("turbo", "balanced")} == {"kokoro"}
    assert PROFILE_MODELS["lite"].tts == "piper"


def test_load_benchmark(paths: SantroPaths) -> None:
    assert load_benchmark(paths.benchmark) is None
    paths.benchmark.write_text(json.dumps(benchmark(extra_field="ok")))
    loaded = load_benchmark(paths.benchmark)
    assert loaded is not None and loaded.recommended_profile == "balanced"
    paths.benchmark.write_text("{not json")
    assert load_benchmark(paths.benchmark) is None


def test_resolve_profile_order() -> None:
    bench = Benchmark.model_validate(benchmark(recommended_profile="turbo"))
    assert resolve_profile("lite", bench) == ("lite", "explicit")
    assert resolve_profile(None, bench) == ("turbo", "benchmark")
    assert resolve_profile(None, None) == ("lite", "fallback")


# ----------------------------------------------------------------------------- settings layers


def test_deep_merge() -> None:
    assert deep_merge({"a": {"b": 1, "c": 2}, "d": [1]}, {"a": {"b": 3}, "d": [2]}) == {
        "a": {"b": 3, "c": 2},
        "d": [2],
    }


def test_env_overrides_parse_json() -> None:
    env = {
        "SANTRO__USER__NAME": "Santheesh",
        "SANTRO__VOICE__ENABLED": "false",
        "SANTRO__WATCHERS__GITHUB_CI__REPOS": '["a/b"]',
        "SANTRO_HOME": "/ignored",
        "OTHER": "x",
    }
    assert env_overrides(env) == {
        "user": {"name": "Santheesh"},
        "voice": {"enabled": False},
        "watchers": {"github_ci": {"repos": ["a/b"]}},
    }


def test_defaults_without_files(paths: SantroPaths) -> None:
    store = SettingsStore(paths, environ={})
    settings = store.load()
    assert settings.profile == "lite" and store.profile_source == "fallback"
    assert settings.models == PROFILE_MODELS["lite"]
    assert settings.cloud.enabled is False, "cloud is opt-in"
    assert settings.voice.wakeword == "hey_santro"


def test_benchmark_picks_profile_and_models(paths: SantroPaths) -> None:
    paths.benchmark.write_text(json.dumps(benchmark(recommended_profile="turbo")))
    store = SettingsStore(paths, environ={})
    settings = store.load()
    assert settings.profile == "turbo" and store.profile_source == "benchmark"
    assert settings.models.main == "qwen3:14b"


def test_user_layer_and_env_override(paths: SantroPaths) -> None:
    paths.benchmark.write_text(json.dumps(benchmark(recommended_profile="turbo")))
    paths.config_file.write_text(
        'profile = "balanced"\n[models]\nmain = "llama3.1:8b"\n[user]\nname = "S"\n'
    )
    store = SettingsStore(paths, environ={"SANTRO__USER__NAME": "Env"})
    settings = store.load()
    assert settings.profile == "balanced" and store.profile_source == "explicit"
    assert settings.models.main == "llama3.1:8b"
    assert settings.models.router == PROFILE_MODELS["balanced"].router
    assert settings.user.name == "Env"


def test_invalid_toml_and_values(paths: SantroPaths) -> None:
    paths.config_file.write_text("this is = = not toml")
    with pytest.raises(SettingsError, match="not valid TOML"):
        SettingsStore(paths, environ={}).load()
    paths.config_file.write_text("[voice]\nsensitivity = 7\n")
    with pytest.raises(SettingsError, match=r"voice\.sensitivity"):
        SettingsStore(paths, environ={}).load()


def test_patch_persists_only_user_layer(paths: SantroPaths) -> None:
    store = SettingsStore(paths, environ={"SANTRO__USER__NAME": "FromEnv"})
    store.load()
    patched = store.apply_patch(
        SettingsPatch.model_validate(
            {"user": {"city": "Chennai", "timezone": "Asia/Kolkata"}, "voice": {"ptt_only": True}}
        )
    )
    assert patched.user.city == "Chennai" and patched.voice.ptt_only is True
    assert patched.user.name == "FromEnv"
    on_disk = tomllib.loads(paths.config_file.read_text())
    assert on_disk == {
        "user": {"city": "Chennai", "timezone": "Asia/Kolkata"},
        "voice": {"ptt_only": True},
    }, "env + derived values are never persisted"

    cleared = store.apply_patch(SettingsPatch.model_validate({"user": {"city": None}}))
    assert cleared.user.city is None
    assert "city" not in tomllib.loads(paths.config_file.read_text())["user"]

    reloaded = SettingsStore(paths, environ={}).load()
    assert reloaded.voice.ptt_only is True and reloaded.user.timezone == "Asia/Kolkata"


def test_patch_profile_rederives_models(paths: SantroPaths) -> None:
    store = SettingsStore(paths, environ={})
    store.load()
    settings = store.apply_patch(SettingsPatch(profile="turbo"))
    assert settings.models == PROFILE_MODELS["turbo"]


def test_invalid_patch_writes_nothing(paths: SantroPaths) -> None:
    store = SettingsStore(paths, environ={})
    store.load()
    store.apply_patch(SettingsPatch.model_validate({"user": {"name": "Ok"}}))
    before = paths.config_file.read_text()
    # Bypass request validation to prove the store re-validates the merged result before writing.
    sneaky = SettingsPatch.model_construct(
        voice=VoiceSettingsPatch.model_construct(sensitivity=5.0)
    )
    with pytest.raises(ValidationError):
        store.apply_patch(sneaky)
    assert paths.config_file.read_text() == before
    assert store.settings.voice.sensitivity == 0.5


def test_example_toml_is_valid(paths: SantroPaths) -> None:
    example = (REPO_ROOT / "santro.example.toml").read_text()
    paths.config_file.write_text(example)
    settings = SettingsStore(paths, environ={}).load()
    assert settings.user.name


def test_core_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("SANTRO_LOG_LEVEL", "debug")
    env = CoreEnv()
    assert env.log_level == "debug" and env.home == Path(os.environ["SANTRO_HOME"])
