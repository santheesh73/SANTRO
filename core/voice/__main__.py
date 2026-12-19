"""``python -m voice`` — the voice process and its setup commands.

* ``python -m voice`` / ``run``: started by the core (``SANTRO_VOICE_TOKEN`` set). Prints the
  handshake JSON line on stdout, then serves commands until ``shutdown`` or its parent exits.
* ``python -m voice setup [--only stt,wakeword,tts]``: download the models for your profile.
* ``python -m voice check``: list missing models (exit 1 if any).
* ``python -m voice devices``: list audio devices (ids for ``[voice] input_device``).
* ``python -m voice mic``: record 3 s and say whether Santro hears you (silence, too quiet, speech).
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import logging
import logging.handlers
import os
import sys
import threading
from collections.abc import Sequence
from pathlib import Path

import structlog

from voice.ipc import TOKEN_ENV, Handshake, VoiceConfig

LOG_MAX_BYTES = 5 * 1024 * 1024
LOG_BACKUPS = 3


def _configure_logging(log_file: Path | None) -> None:
    """JSON lines to ``log_file`` (rotated at 5 MB, 3 kept) or stderr."""
    handler: logging.Handler
    if log_file is not None:
        handler = logging.handlers.RotatingFileHandler(
            log_file, maxBytes=LOG_MAX_BYTES, backupCount=LOG_BACKUPS, encoding="utf-8"
        )
    else:
        handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(logging.Formatter("%(message)s"))
    logger = logging.getLogger("voice")
    logger.handlers[:] = [handler]
    logger.setLevel(logging.INFO)
    logger.propagate = False
    structlog.configure(
        processors=[
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            structlog.processors.JSONRenderer(),
        ],
        wrapper_class=structlog.make_filtering_bound_logger(logging.INFO),
        logger_factory=lambda *_names: logger,  # every module's lines go to one JSON file
        cache_logger_on_first_use=True,
    )


def _config_from_settings() -> VoiceConfig:
    from santro.config import SettingsStore, get_paths
    from santro.voice_bridge.config import voice_config

    paths = get_paths()
    return voice_config(SettingsStore(paths).load(), paths)


def _handshake(handshake: Handshake) -> None:
    sys.stdout.write(handshake.model_dump_json(exclude_none=True) + "\n")
    sys.stdout.flush()


def _watch_parent(loop: asyncio.AbstractEventLoop, stop: asyncio.Event) -> None:
    """Exit when the core dies (stdin closes), so no orphan keeps the microphone open.

    A daemon thread (not the loop's executor): ``asyncio.run`` must not wait for it on exit.
    """

    def read() -> None:
        with contextlib.suppress(OSError, ValueError):
            sys.stdin.read()
        with contextlib.suppress(RuntimeError):  # loop already closed
            loop.call_soon_threadsafe(stop.set)

    threading.Thread(target=read, name="parent-watch", daemon=True).start()


async def _run(args: argparse.Namespace) -> int:
    token = os.environ.get(TOKEN_ENV, "")
    if len(token) < 16:
        _handshake(Handshake(ok=False, reason=f"{TOKEN_ENV} is missing (the core starts this)"))
        return 2
    try:
        from voice.server import FakeOptions, VoiceServer
    except ImportError as exc:
        _handshake(
            Handshake(
                ok=False,
                reason=f"Voice dependencies missing ({exc.name}): run `uv sync --extra voice`",
            )
        )
        return 2
    fake = (
        FakeOptions(
            input_wavs=[Path(p) for p in args.input_wav],
            transcripts=list(args.fake_transcript),
            speed=args.speed,
        )
        if args.fake
        else None
    )
    server = VoiceServer(token, fake)
    _handshake(server.handshake)
    stop = asyncio.Event()
    serving = asyncio.ensure_future(server.serve())
    _watch_parent(asyncio.get_running_loop(), stop)
    stopped = asyncio.ensure_future(stop.wait())
    await asyncio.wait({serving, stopped}, return_when=asyncio.FIRST_COMPLETED)
    if not serving.done():
        serving.cancel()
        await asyncio.gather(serving, return_exceptions=True)
    stopped.cancel()
    return 0


def latency_report(log_file: Path, last: int) -> int:
    """Print the recent turns' latency (end of speech → first audio) and p50/p90."""
    turns = []
    if log_file.exists():
        for line in log_file.read_text(encoding="utf-8").splitlines():
            with contextlib.suppress(ValueError):
                entry = json.loads(line)
                if entry.get("event") == "voice.latency":
                    turns.append(entry)
    if not turns:
        print(f"No voice turns logged yet in {log_file}.")
        return 1
    turns = turns[-last:]
    print(f"{'time':20} {'total':>7} {'stt':>6} {'core':>6} {'tts':>6}  (ms)")
    for turn in turns:
        print(
            f"{turn.get('timestamp', '')[:19]:20} {turn['voice_latency_ms']:>7} "
            f"{turn['stt_ms']:>6} {turn['core_ms']:>6} {turn['tts_ms']:>6}"
        )
    totals = sorted(t["voice_latency_ms"] for t in turns)
    p50 = totals[len(totals) // 2]
    p90 = totals[min(len(totals) - 1, int(len(totals) * 0.9))]
    print(f"\n{len(totals)} turns: p50 {p50} ms, p90 {p90} ms (turbo target ≈ 1000 ms)")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m voice", description="Santro voice process")
    sub = parser.add_subparsers(dest="command")
    run = sub.add_parser("run", help="serve the core (default)")
    for target in (parser, run):
        target.add_argument("--fake", action="store_true", help=argparse.SUPPRESS)
        target.add_argument("--input-wav", action="append", default=[], help=argparse.SUPPRESS)
        target.add_argument(
            "--fake-transcript", action="append", default=[], help=argparse.SUPPRESS
        )
        target.add_argument("--speed", type=float, default=1.0, help=argparse.SUPPRESS)
        target.add_argument("--log-file", type=Path, default=None, help=argparse.SUPPRESS)
    setup = sub.add_parser("setup", help="download the speech models for your profile")
    setup.add_argument("--only", default=None, help="comma-separated: stt,wakeword,tts")
    setup.add_argument("--model-dir", type=Path, default=None, help="download here instead")
    setup.add_argument("--stt-model", default=None, help="whisper size, e.g. tiny.en")
    sub.add_parser("check", help="list missing speech models")
    sub.add_parser("devices", help="list audio input/output devices")
    mic = sub.add_parser("mic", help="record a few seconds: does Santro hear you?")
    mic.add_argument("--seconds", type=float, default=3.0)
    mic.add_argument("--device", default=None, help="an input id from `devices`")
    phrase = sub.add_parser("wakephrase", help="measure the wake word on your own voice")
    phrase.add_argument("--attempts", type=int, default=10)
    phrase.add_argument("--seconds", type=float, default=4.0)
    phrase.add_argument("--device", default=None, help="an input id from `devices`")
    phrase.add_argument(
        "--prompt", action="store_true", help="try Whisper with the wake phrase as a hint"
    )
    latency = sub.add_parser("latency", help="summarise voice_latency_ms from the voice log")
    latency.add_argument("--last", type=int, default=20, help="how many recent turns to show")
    args = parser.parse_args(argv)

    if args.command == "setup":
        from voice.models import setup as run_setup

        only = {s.strip() for s in args.only.split(",")} if args.only else None
        config = _config_from_settings()
        overrides = {
            "model_dir": str(args.model_dir.expanduser()) if args.model_dir else None,
            "stt_model": args.stt_model,
        }
        config = config.model_copy(update={k: v for k, v in overrides.items() if v})
        return run_setup(config, only=only)
    if args.command == "check":
        from voice.models import missing

        absent = missing(_config_from_settings())
        print("missing: " + ", ".join(absent) if absent else "All voice models are present.")
        return 1 if absent else 0
    if args.command == "latency":
        from santro.config import get_paths

        return latency_report(get_paths().logs / "voice.jsonl", args.last)
    if args.command == "mic":
        from voice.mictest import run as mic_test

        device = args.device or _config_from_settings().input_device
        return mic_test(device, args.seconds)
    if args.command == "wakephrase":
        from voice.stt import WhisperSTT
        from voice.wakecheck import stt_prompt
        from voice.wakephrase import run as wake_phrase

        config = _config_from_settings()
        return wake_phrase(
            attempts=args.attempts,
            seconds=args.seconds,
            device=args.device or config.input_device,
            wakeword=config.wakeword,
            sensitivity=config.sensitivity,
            model_dir=Path(config.model_dir),
            wakeword_dir=Path(config.wakeword_dir),
            stt=WhisperSTT(
                config.stt_model,
                model_dir=Path(config.model_dir),
                device=config.stt_device,
                compute_type=config.stt_compute,
                language=config.language,
                initial_prompt=None
                if args.no_prompt
                else stt_prompt(
                    config.wakeword, Path(config.wakeword_dir), verify=config.verify_wake
                ),
            ),
        )
    if args.command == "devices":
        from voice.capture import list_devices

        print(json.dumps(list_devices(), indent=2))
        return 0
    _configure_logging(args.log_file)
    # ZeroMQ's asyncio integration needs a selector loop (Windows defaults to Proactor), and the
    # voice process never spawns subprocesses itself.
    return asyncio.run(_run(args), loop_factory=asyncio.SelectorEventLoop)


if __name__ == "__main__":
    raise SystemExit(main())
