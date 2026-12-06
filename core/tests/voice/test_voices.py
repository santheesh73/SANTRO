"""Male and female voices: the catalog, what setup fetches, and switching while running."""

from __future__ import annotations

from pathlib import Path

import pytest

from voice import voices
from voice.ipc import Configure, VoiceConfig
from voice.models import assets, missing


def config(tmp_path: Path, **extra: object) -> VoiceConfig:
    return VoiceConfig(model_dir=str(tmp_path), wakeword_dir=str(tmp_path / "ww"), **extra)


def test_every_engine_offers_both_genders() -> None:
    for engine in ("kokoro", "piper"):
        listed = voices.voices_for(engine)  # type: ignore[arg-type]
        assert {v.gender for v in listed} == {"female", "male"}
        for gender in ("female", "male"):
            default = voices.find(voices.DEFAULTS[(engine, gender)])  # type: ignore[index]
            assert default is not None and (default.engine, default.gender) == (engine, gender)
    for voice in voices.voices_for("piper"):
        region, _name, quality = voice.id.split("-", 2)  # Piper ids: region-name-quality
        assert region.startswith("en_") and quality in {"low", "medium", "high"}
    for voice in voices.voices_for("kokoro"):
        assert voice.id[:2] in {"af", "am", "bf", "bm"}
        assert voice.gender == ("female" if voice.id[1] == "f" else "male")
        assert voice.accent == ("British" if voice.id[0] == "b" else "American")


def test_gender_voice_keeps_a_matching_voice() -> None:
    assert voices.gender_voice("piper", "female", "en_GB-alan-medium") == "en_GB-jenny_dioco-medium"
    assert voices.gender_voice("piper", "female", "en_US-amy-medium") == "en_US-amy-medium"
    assert voices.gender_voice("kokoro", "male", "af_heart") == "bm_george"
    assert voices.gender_voice("kokoro", "male", "am_michael") == "am_michael"
    assert voices.gender_voice("kokoro", "female", "custom_voice") == "bf_emma"


def test_installed_checks_the_files(tmp_path: Path) -> None:
    assert not voices.installed("en_GB-jenny_dioco-medium", "piper", tmp_path, "lite")
    model, meta = voices.piper_files(tmp_path, "en_GB-jenny_dioco-medium")
    model.parent.mkdir(parents=True)
    model.write_bytes(b"onnx")
    assert not voices.installed("en_GB-jenny_dioco-medium", "piper", tmp_path, "lite")
    meta.write_text("{}")
    assert voices.installed("en_GB-jenny_dioco-medium", "piper", tmp_path, "lite")
    kokoro_model, kokoro_voices = voices.kokoro_files(tmp_path, "balanced")
    kokoro_model.parent.mkdir(parents=True)
    kokoro_model.write_bytes(b"onnx")
    kokoro_voices.write_bytes(b"voices")
    assert voices.installed("bf_emma", "kokoro", tmp_path, "balanced")
    assert not voices.installed("bf_emma", "kokoro", tmp_path, "lite"), "lite uses the int8 model"


def test_setup_fetches_a_male_and_a_female_piper_voice(tmp_path: Path) -> None:
    fetched = {a.path.name for a in assets(config(tmp_path, tts_voice="en_US-ryan-medium"))}
    for voice in ("en_US-ryan-medium", "en_GB-alan-medium", "en_GB-jenny_dioco-medium"):
        assert {f"{voice}.onnx", f"{voice}.onnx.json"} <= fetched


def test_only_the_configured_voice_is_required(tmp_path: Path) -> None:
    """A PC set up before spare voices existed keeps working until setup runs again."""
    for name in voices.piper_files(tmp_path, "en_GB-alan-medium"):
        name.parent.mkdir(parents=True, exist_ok=True)
        name.write_bytes(b"x")
    absent = missing(config(tmp_path))
    assert not any("alan" in n or "jenny" in n for n in absent)


async def test_the_running_voice_process_switches_voice() -> None:
    pytest.importorskip("numpy", reason="needs the voice extra")
    from voice.server import FakeOptions, VoiceServer

    token = "s" * 32
    server = VoiceServer(token, fake=FakeOptions())
    try:
        male = VoiceConfig(tts_engine="piper", tts_voice="en_GB-alan-medium")
        assert (await server.handle(Configure(token=token, config=male))).ok
        assert server.pipeline is not None
        bank = server.pipeline.engines.tts
        assert server.pipeline.mode.voice == "en_GB-alan-medium"
        first = bank.synthesizer(server.pipeline.mode)
        sensitivity_only = male.model_copy(update={"sensitivity": 0.7})
        assert (await server.handle(Configure(token=token, config=sensitivity_only))).ok
        assert server.pipeline.engines.tts is bank, "nothing reloads unless the voice changes"
        assert bank.synthesizer(server.pipeline.mode) is first
        female = male.model_copy(update={"tts_voice": "en_GB-jenny_dioco-medium"})
        assert (await server.handle(Configure(token=token, config=female))).ok
        assert server.pipeline.mode.voice == "en_GB-jenny_dioco-medium"
        assert getattr(bank.synthesizer(server.pipeline.mode), "voice", None) == (
            "en_GB-jenny_dioco-medium"
        )
        assert server.pipeline.config.tts_voice == "en_GB-jenny_dioco-medium"
    finally:
        await server.aclose()
