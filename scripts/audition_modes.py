#!/usr/bin/env python3
"""Hear every voice mode, and time its effects (voice modes, contract 1.7.0).

    uv run --extra voice python scripts/audition_modes.py           # SANTRO_HOME/audition/*.wav
    uv run --extra voice python scripts/audition_modes.py --bench   # also: tts and fx p50/p95
    uv run --extra voice python scripts/audition_modes.py --mode monster --mode work
    uv run --extra voice python scripts/audition_modes.py --fake    # no models (smoke test)

Each mode speaks three sentences with the voice it resolves to on this PC (your settings and
downloaded voices), through its effects chain. The effects budget is 30 ms per sentence.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

import numpy as np

from santro.bus import EventBus
from santro.config import SettingsStore
from santro.config.paths import get_paths
from santro.modes import ModeManager, ModeRegistry
from santro.voice_bridge.config import voice_config
from voice.audio import resample, to_int16, write_wav
from voice.fx import pedalboard_available
from voice.server import FakeOptions, synth_factory
from voice.voicebank import Rendered, VoiceBank

SENTENCES = (
    "Good morning. You have three meetings today, and the first one starts at ten.",
    "I opened Visual Studio Code and set the volume to forty percent.",
    "Should I send that email to Priya? Say yes or no.",
)
OUT_RATE = 24_000
FX_BUDGET_MS = 30


def percentile(values: Sequence[int], pct: float) -> int:
    ordered = sorted(values)
    index = min(len(ordered) - 1, round(pct / 100 * (len(ordered) - 1)))
    return ordered[index]


def to_out(rendered: Rendered) -> np.ndarray:
    return resample(rendered.audio, rendered.rate, OUT_RATE)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--mode", action="append", help="only these modes (repeatable)")
    parser.add_argument("--bench", action="store_true", help="render each sentence 10 times")
    parser.add_argument("--runs", type=int, default=10, help="renders per sentence with --bench")
    parser.add_argument("--fake", action="store_true", help="fake TTS: no models needed")
    parser.add_argument("--out", type=Path, help="folder for the WAVs (default: SANTRO_HOME)")
    args = parser.parse_args(argv)

    paths = get_paths()
    store = SettingsStore(paths)
    settings = store.load()
    manager = ModeManager(ModeRegistry(paths.modes, paths.voice_models), store, EventBus())
    wanted = args.mode or manager.registry.ids()
    unknown = [m for m in wanted if manager.registry.get(m) is None]
    if unknown:
        print(f"Unknown mode(s): {', '.join(unknown)}", file=sys.stderr)
        return 2
    out = args.out or paths.home / "audition"
    out.mkdir(parents=True, exist_ok=True)
    fake = FakeOptions() if args.fake else None
    bank = VoiceBank(synth_factory(voice_config(settings, paths), fake))
    if not pedalboard_available():
        print("pedalboard isn't installed: effects are skipped (`uv sync --extra voice`).")

    print(f"{'mode':<10} {'voice':<28} {'tts p50':>8} {'fx p50':>7} {'fx p95':>7}  file")
    over_budget = False
    for mode_id in wanted:
        info = manager.info(mode_id)
        mode = manager.voice(mode_id)
        bank.preload(mode)
        tts_ms: list[int] = []
        fx_ms: list[int] = []
        clips: list[np.ndarray] = []
        if mode.earcon:
            clips.append(to_out(bank.earcon(mode)))
        for sentence in SENTENCES:
            for run in range(args.runs if args.bench else 1):
                rendered = bank.render(sentence, mode)
                tts_ms.append(rendered.tts_ms)
                fx_ms.append(rendered.fx_ms)
                if run == 0:
                    clips.append(to_out(rendered))
                    clips.append(np.zeros(OUT_RATE // 3, dtype=np.float32))
        path = out / f"{mode_id}.wav"
        write_wav(path, to_int16(np.concatenate(clips)), OUT_RATE)
        fx_p95 = percentile(fx_ms, 95)
        over_budget |= fx_p95 > FX_BUDGET_MS
        print(
            f"{mode_id:<10} {info.tts.voice[:28]:<28} {percentile(tts_ms, 50):>6}ms "
            f"{percentile(fx_ms, 50):>5}ms {fx_p95:>5}ms  {path}"
        )
        for warning in info.warnings:
            print(f"           ! {warning}")
    if args.bench:
        verdict = "over budget on this PC" if over_budget else "within budget"
        print(f"\nEffects budget {FX_BUDGET_MS} ms per sentence (p95): {verdict}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
