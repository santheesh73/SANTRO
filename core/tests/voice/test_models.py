"""What ``python -m voice setup`` downloads for each profile, and the download itself (mocked)."""

from __future__ import annotations

from pathlib import Path

import httpx
import respx

from voice.ipc import VoiceConfig
from voice.models import KOKORO_RELEASE, assets, missing, piper_url, setup
from voice.wakeword import OWW_RELEASE


def config(tmp_path: Path, **extra: object) -> VoiceConfig:
    return VoiceConfig(model_dir=str(tmp_path), wakeword_dir=str(tmp_path / "ww"), **extra)


def test_assets_per_profile(tmp_path: Path) -> None:
    lite = {a.path.name: a.url for a in assets(config(tmp_path))}
    assert lite["hey_jarvis_v0.1.onnx"] == OWW_RELEASE + "hey_jarvis_v0.1.onnx"
    assert lite["en_GB-alan-medium.onnx"].endswith("/en/en_GB/alan/medium/en_GB-alan-medium.onnx")
    turbo = {a.path.name for a in assets(config(tmp_path, profile="turbo", tts_engine="kokoro"))}
    assert {"kokoro-v1.0.onnx", "voices-v1.0.bin"} <= turbo
    small = {a.path.name for a in assets(config(tmp_path, profile="lite", tts_engine="kokoro"))}
    assert "kokoro-v1.0.int8.onnx" in small
    assert piper_url("en_US-lessac-low", ".onnx.json").endswith(
        "en/en_US/lessac/low/en_US-lessac-low.onnx.json"
    )


def test_missing_lists_whisper_first(tmp_path: Path) -> None:
    names = missing(config(tmp_path))
    assert names[0] == "whisper-base" and "melspectrogram.onnx" in names


def test_setup_downloads_only_what_is_missing(tmp_path: Path) -> None:
    cfg = config(tmp_path, profile="turbo", tts_engine="kokoro")
    (tmp_path / "openwakeword").mkdir()
    (tmp_path / "openwakeword" / "melspectrogram.onnx").write_bytes(b"already here")
    lines: list[str] = []
    with respx.mock(assert_all_called=False) as api:
        oww = api.get(url__startswith=OWW_RELEASE).respond(200, content=b"onnx-bytes")
        kokoro = api.get(url__startswith=KOKORO_RELEASE).respond(200, content=b"kokoro")
        code = setup(cfg, only={"wakeword", "tts"}, out=lines.append)
    assert code == 0, lines
    assert oww.call_count == 2 and kokoro.call_count == 2
    assert (tmp_path / "openwakeword" / "melspectrogram.onnx").read_bytes() == b"already here"
    assert (tmp_path / "kokoro" / "voices-v1.0.bin").read_bytes() == b"kokoro"
    assert not list(tmp_path.rglob("*.part"))
    assert "melspectrogram.onnx: present" in lines


def test_failed_download_leaves_nothing_behind(tmp_path: Path) -> None:
    lines: list[str] = []
    with respx.mock(assert_all_called=False) as api:
        api.get(url__startswith=OWW_RELEASE).mock(side_effect=httpx.ConnectError("offline"))
        code = setup(config(tmp_path), only={"wakeword"}, out=lines.append)
    assert code == 1 and any("FAILED" in line for line in lines)
    assert not (tmp_path / "openwakeword" / "hey_jarvis_v0.1.onnx").exists()
    assert not list(tmp_path.rglob("*.part"))


def test_latency_report(tmp_path: Path, capsys: object) -> None:
    import json

    from voice.__main__ import latency_report

    log = tmp_path / "voice.jsonl"
    assert latency_report(log, 10) == 1
    rows = [
        {
            "event": "voice.latency",
            "voice_latency_ms": ms,
            "stt_ms": 200,
            "core_ms": 300,
            "tts_ms": 150,
            "timestamp": "2026-11-24T10:00:00Z",
        }
        for ms in (900, 1100, 1300)
    ]
    log.write_text("\n".join([json.dumps({"event": "other"}), *map(json.dumps, rows)]) + "\n")
    assert latency_report(log, 10) == 0
    out = capsys.readouterr().out  # type: ignore[attr-defined]
    assert "3 turns: p50 1100 ms, p90 1300 ms" in out
