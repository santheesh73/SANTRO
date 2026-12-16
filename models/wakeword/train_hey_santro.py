"""Train Santro's "hey santro" wake word → ``~/.santro/wakeword/hey_santro.onnx``.

    uv sync --extra voice --extra wakeword
    uv run python models/wakeword/train_hey_santro.py            # full run (see README.md)
    uv run python models/wakeword/train_hey_santro.py --smoke    # CI: tiny end-to-end run
    uv run python models/wakeword/train_hey_santro.py --eval-only --eval-minutes 60

Piper voices are downloaded on first use into ``~/.santro/models/voice/piper-training``. The
voice process picks up the new model automatically the next time it starts.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from dataclasses import asdict, replace
from pathlib import Path


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--smoke", action="store_true", help="tiny config for CI")
    parser.add_argument("--eval-only", action="store_true", help="only run the false-trigger test")
    parser.add_argument("--eval-minutes", type=float, help="length of the false-trigger test")
    parser.add_argument("--output", type=Path, help="model path (default: ~/.santro/wakeword/)")
    parser.add_argument("--model-dir", type=Path, help="voice model folder (feature models)")
    parser.add_argument("--voices-dir", type=Path, help="where Piper training voices live")
    parser.add_argument("--voices", help="comma-separated Piper voices to use")
    parser.add_argument("--positives-dir", type=Path, help="your own recordings of the phrase")
    parser.add_argument("--negatives-dir", type=Path, help="audio that must never wake Santro")
    parser.add_argument(
        "--negative-features", type=Path, help="openWakeWord ACAV100M features (.npy)"
    )
    parser.add_argument("--positives", type=int)
    parser.add_argument("--steps", type=int)
    parser.add_argument("--max-false-per-hour", type=float)
    parser.add_argument(
        "--threshold", type=float, help="score that counts as a wake (default 0.5; try 0.8)"
    )
    parser.add_argument(
        "--negative-weight", type=float, help="how much a false wake costs (default 3)"
    )
    parser.add_argument(
        "--cache-dir",
        type=Path,
        help="where the generated training data is kept (default: next to the model); "
        "a retry with the same data settings skips the long synthesis",
    )
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--cuda", action="store_true", help="synthesize on the GPU")
    parser.add_argument("--report", type=Path, help="also write the JSON report here")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    from santro.config import get_paths
    from voice.ipc import VoiceConfig
    from voice.models import setup as fetch_models
    from voice.training.pipeline import TrainConfig, evaluate_only, run
    from voice.training.synth import FULL_VOICES, SMOKE_VOICES, PiperBank, download_piper_voice
    from voice.wakeword import EMBEDDING, MELSPEC

    paths = get_paths()
    model_dir = (args.model_dir or paths.voice_models).expanduser()
    voices_dir = (args.voices_dir or model_dir / "piper-training").expanduser()
    output = (args.output or paths.wakeword / "hey_santro.onnx").expanduser()

    config = TrainConfig.smoke() if args.smoke else TrainConfig()
    overrides = {
        "eval_minutes": args.eval_minutes,
        "positives": args.positives,
        "steps": args.steps,
        "max_false_per_hour": args.max_false_per_hour,
        "threshold": args.threshold,
        "negative_weight": args.negative_weight,
        "positives_dir": args.positives_dir,
        "negatives_dir": args.negatives_dir,
        "negative_features": args.negative_features,
    }
    config = replace(
        config, seed=args.seed, **{k: v for k, v in overrides.items() if v is not None}
    )

    print("Feature models (openWakeWord) …")
    if fetch_models(VoiceConfig(model_dir=str(model_dir)), only={"wakeword"}) != 0:
        return 2
    feature_models = (model_dir / "openwakeword" / MELSPEC, model_dir / "openwakeword" / EMBEDDING)

    names = (
        tuple(args.voices.split(","))
        if args.voices
        else (SMOKE_VOICES if args.smoke else FULL_VOICES)
    )
    print(f"Piper voices ({len(names)}) …")
    try:
        synth = PiperBank.load(names, voices_dir, download=download_piper_voice, use_cuda=args.cuda)
    except ValueError as exc:
        print(f"error: {exc} (are the Piper voices reachable on huggingface.co?)", file=sys.stderr)
        return 2

    if args.eval_only:
        if not output.exists():
            print(f"error: no model at {output}; train one first", file=sys.stderr)
            return 2
        result = evaluate_only(config, synth=synth, feature_models=feature_models, model=output)
        print(json.dumps(result, indent=2))
        limit = config.max_false_per_hour
        return 1 if limit is not None and result["false_triggers_per_hour"] > limit else 0

    try:
        report = run(
            config,
            synth=synth,
            feature_models=feature_models,
            output=output,
            cache_dir=(args.cache_dir or output.parent / "cache").expanduser(),
        )
    except ValueError as exc:  # e.g. a recordings folder that is empty
        print(f"error: {exc}", file=sys.stderr)
        return 2
    summary = asdict(report)
    print(
        json.dumps(
            {
                k: summary[k]
                for k in ("examples", "validation", "streaming", "timings_s", "passed", "problems")
            },
            indent=2,
        )
    )
    if args.report:
        args.report.write_text(json.dumps(summary, indent=2))
    return 0 if report.passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
