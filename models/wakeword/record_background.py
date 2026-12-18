"""Record everyday background audio from the microphone, for wake-word training.

    uv run --extra voice python models/wakeword/record_background.py --out D:\\SANTRO\\my_background

Leave it running while you talk, work, watch videos or have the TV on (60 minutes by default).
It saves a 16 kHz WAV file every five minutes, so stopping early (Ctrl+C) keeps what was recorded.
Do not say "hey santro" while it runs: these clips teach the model what must NOT wake Santro.
Then train with ``--negatives-dir`` pointing at that folder.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from collections.abc import Sequence
from pathlib import Path

import numpy as np


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--out", type=Path, default=Path.home() / "hey_santro_background")
    parser.add_argument("--minutes", type=float, default=60.0, help="how long to record in total")
    parser.add_argument("--chunk", type=float, default=5.0, help="minutes per saved file")
    parser.add_argument("--device", default=None, help="an input id from `python -m voice devices`")
    args = parser.parse_args(argv)

    from voice.audio import write_wav
    from voice.mictest import dbfs, record

    args.out.mkdir(parents=True, exist_ok=True)
    existing = len(list(args.out.glob("background_*.wav")))
    total = max(1, round(args.minutes / args.chunk))
    print(f"Recording {args.minutes:g} minutes into {args.out}. Press Ctrl+C to stop early.")
    print("Carry on as normal: talk, work, watch videos. Do not say “hey santro”.\n")
    saved = 0
    try:
        for index in range(total):
            frames = asyncio.run(record(args.device, args.chunk * 60))
            if not frames:
                print("No audio arrived. Check `python -m voice devices`.", file=sys.stderr)
                return 2
            audio = np.concatenate(frames)
            peak = float(np.max(np.abs(audio.astype(np.float64)))) or 1.0
            if dbfs(peak) < -60:
                print(f"  part {index + 1}/{total}: silent, not saved (is the mic muted?)")
                continue
            saved += 1
            write_wav(args.out / f"background_{existing + saved:03d}.wav", audio)
            print(f"  part {index + 1}/{total} saved ({saved * args.chunk:g} min so far)")
    except KeyboardInterrupt:
        print("\nStopped early.")
    print(f"\nDone: {existing + saved} files in {args.out}.")
    print(f"Train with:  --negatives-dir {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
