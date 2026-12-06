"""Voice-mode effects: every preset stays at or under -1 dBFS, keeps the sentence's length,
renders fast enough, and degrades to the guard alone without pedalboard."""

from __future__ import annotations

import sys
import time
from pathlib import Path

import numpy as np
import pytest

from santro.modes.registry import BUILTIN_IDS, ModeRegistry
from voice import fx as fx_module
from voice.earcons import RATE as EARCON_RATE
from voice.earcons import earcon
from voice.fx import PEAK, FxChain, guard, pedalboard_available, pitch_ratio, varispeed
from voice.ipc import FxConfig, ModeVoice
from voice.tts import FakeTTS
from voice.voicebank import VoiceBank

RATE = 24_000
needs_pedalboard = pytest.mark.skipif(not pedalboard_available(), reason="pedalboard missing")


def speech_like(seconds: float = 2.0, level: float = 0.95) -> np.ndarray:
    """Loud harmonic bursts: worst case for clipping after shelves, drive and reverb."""
    t = np.arange(int(RATE * seconds)) / RATE
    wave = sum(np.sin(2 * np.pi * f * t) / k for k, f in enumerate((140, 280, 560, 1120), 1))
    bursts = 0.5 + 0.5 * np.sign(np.sin(2 * np.pi * 3 * t))
    audio = wave * bursts
    return (level * audio / np.max(np.abs(audio))).astype(np.float32)


def preset_fx(mode_id: str, tmp_path: Path) -> FxConfig:
    mode = ModeRegistry(tmp_path / "modes", tmp_path / "voice").require(mode_id)
    return FxConfig(**mode.fx.model_dump())


def test_guard_only_scales_down() -> None:
    loud = np.array([0.0, 1.5, -2.0], dtype=np.float32)
    assert np.max(np.abs(guard(loud))) == pytest.approx(PEAK, rel=1e-5)
    quiet = np.array([0.1, -0.2], dtype=np.float32)
    assert np.array_equal(guard(quiet), quiet)
    assert guard(np.zeros(0, dtype=np.float32)).size == 0


@needs_pedalboard
@pytest.mark.parametrize("mode_id", BUILTIN_IDS)
def test_presets_peak_length_and_time(mode_id: str, tmp_path: Path) -> None:
    chain = FxChain(preset_fx(mode_id, tmp_path), RATE)
    assert chain.active is (mode_id != "normal")
    audio = speech_like()
    chain(audio[:2400])  # warm-up, like VoiceBank.preload
    started = time.perf_counter()
    out = chain(audio)
    elapsed_ms = (time.perf_counter() - started) * 1000
    assert out.dtype == np.float32 and out.ndim == 1
    expected = len(varispeed(audio, chain.fx.pitch_semitones))
    assert abs(len(out) - expected) <= 1
    assert float(np.max(np.abs(out))) <= PEAK + 1e-6
    assert np.isfinite(out).all()
    assert elapsed_ms < 60  # budget is 30 ms per sentence on a PC; CI runners are slower


@needs_pedalboard
def test_clear_skips_the_effects(tmp_path: Path) -> None:
    chain = FxChain(preset_fx("monster", tmp_path), RATE)
    audio = speech_like(level=0.5)
    assert np.array_equal(chain(audio, clear=True), audio)
    assert not np.array_equal(chain(audio), audio)


def test_without_pedalboard_only_the_guard_runs(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setitem(sys.modules, "pedalboard", None)  # import fails
    monkeypatch.setattr(fx_module, "_warned", type(fx_module._warned)())
    chain = FxChain(preset_fx("monster", tmp_path), RATE)
    assert not chain.active and fx_module._warned.is_set()
    out = chain(speech_like(level=1.5))
    assert float(np.max(np.abs(out))) <= PEAK + 1e-6


@pytest.mark.parametrize("mode_id", [*BUILTIN_IDS, "custom"])
def test_earcons_are_short_and_quiet(mode_id: str) -> None:
    sound = earcon(mode_id)
    assert 0 < len(sound) <= EARCON_RATE * 0.4
    assert float(np.max(np.abs(sound))) <= 0.5 + 1e-6


def test_voicebank_renders_with_speed_and_timings() -> None:
    tts = FakeTTS()
    bank = VoiceBank(lambda _mode: tts)
    mode = ModeVoice(id="work", speed=1.1, fx=FxConfig(high_shelf_db=1.0))
    rendered = bank.render("Hello there.", mode)
    assert tts.speeds == [1.1]
    assert rendered.rate == tts.sample_rate and rendered.key == mode.key
    assert rendered.tts_ms >= 0 and rendered.fx_ms >= 0
    assert float(np.max(np.abs(rendered.audio))) <= PEAK + 1e-6


def test_varispeed_shifts_pitch_and_tts_keeps_the_timing() -> None:
    t = np.arange(RATE) / RATE
    tone = np.sin(2 * np.pi * 440 * t).astype(np.float32)
    down = varispeed(tone, -12)
    assert len(down) == 2 * len(tone)  # an octave down: twice as long before compensation
    spectrum = np.abs(np.fft.rfft(down))
    assert abs(np.argmax(spectrum) * RATE / len(down) - 220) < 2
    assert pitch_ratio(12) == pytest.approx(2.0)

    tts = FakeTTS(ms_per_char=40)
    bank = VoiceBank(lambda _mode: tts)
    text = "A sentence of medium length for timing."
    plain = bank.render(text, ModeVoice(id="normal", speed=0.92))
    deep = bank.render(text, ModeVoice(id="monster", speed=0.92, fx=FxConfig(pitch_semitones=-3)))
    assert tts.speeds[1] == pytest.approx(0.92 / pitch_ratio(-3))
    assert abs(len(deep.audio) - len(plain.audio)) / len(plain.audio) < 0.02
    clear = bank.render(
        text, ModeVoice(id="monster", speed=0.92, fx=FxConfig(pitch_semitones=-3)), clear=True
    )
    assert tts.speeds[2] == 0.92 and len(clear.audio) == len(plain.audio)
