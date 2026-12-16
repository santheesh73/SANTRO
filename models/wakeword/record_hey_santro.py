"""Record your own "hey santro" clips for wake-word training.

    uv run --extra voice python models/wakeword/record_hey_santro.py

Press Enter, say "hey santro", and repeat. Clips go to ``~/hey_santro_recordings`` as 16 kHz WAV
files (any folder works with ``--out``). Vary distance, speed and tone between clips. Then train
with ``--positives-dir`` pointing at that folder.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from collections.abc import Sequence
from pathlib import Path

import numpy as np

HINTS = (
    "normal voice, close to the microphone",
    "a little faster",
    "slower and clearer",
    "from about one metre away",
    "tired, quiet voice",
    "excited, a bit louder",
    "from across the room",
    "casual, like you are busy",
)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--out", type=Path, default=Path.home() / "hey_santro_recordings")
    parser.add_argument("--count", type=int, default=40, help="how many clips to keep")
    parser.add_argument("--seconds", type=float, default=2.5, help="length of each clip")
    parser.add_argument("--device", default=None, help="an input id from `python -m voice devices`")
    args = parser.parse_args(argv)

    from voice.audio import write_wav
    from voice.mictest import QUIET_DBFS, SPEECH_PROBABILITY, dbfs, record
    from voice.vad import SileroVAD

    args.out.mkdir(parents=True, exist_ok=True)
    vad = SileroVAD()
    kept = len(list(args.out.glob("hey_santro_*.wav")))
    print(f"Saving to {args.out} ({kept} clips already there).")
    print("Press Enter, then say “hey santro”. Type q then Enter to stop.\n")
    done = 0
    while done < args.count:
        hint = HINTS[(kept + done) % len(HINTS)]
        answer = input(f"Clip {done + 1}/{args.count}: {hint}. Press Enter… ")
        if answer.strip().lower().startswith("q"):
            break
        frames = asyncio.run(record(args.device, args.seconds))
        if not frames:
            print("  No audio arrived. Check `python -m voice devices`.", file=sys.stderr)
            return 2
        audio = np.concatenate(frames)
        peak = float(np.max(np.abs(audio.astype(np.float64)))) or 1.0
        speech = sum(1 for frame in frames if vad(frame) >= SPEECH_PROBABILITY)
        if dbfs(peak) < QUIET_DBFS or speech == 0:
            print("  Too quiet or no speech heard: say it again, a bit louder.")
            continue
        done += 1
        write_wav(args.out / f"hey_santro_{kept + done:03d}.wav", audio)
    print(f"\nDone: {kept + done} clips in {args.out}.")
    print(f"Train with:  --positives-dir {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
