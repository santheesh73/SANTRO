"""Which speech models a configuration needs, whether they are present, and fetching them.

``python -m voice setup`` is the only code path that downloads anything; the running voice
process loads local files only. Sources: Hugging Face (faster-whisper, Piper voices) and GitHub
releases (openWakeWord, Kokoro). Silero VAD ships inside the package.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import httpx

from voice.ipc import VoiceConfig
from voice.voices import DEFAULTS, KOKORO_VOICES, kokoro_files, piper_files
from voice.wakeword import EMBEDDING, FALLBACK, MELSPEC, OWW_RELEASE

KOKORO_RELEASE = "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/"
PIPER_VOICES = "https://huggingface.co/rhasspy/piper-voices/resolve/main/"


@dataclass(frozen=True, slots=True)
class Asset:
    group: str  # wakeword | tts
    path: Path
    url: str


def piper_url(voice: str, suffix: str) -> str:
    """``en_GB-alan-medium`` → ``en/en_GB/alan/medium/en_GB-alan-medium.onnx``."""
    region, name, quality = voice.split("-", 2)
    lang = region.split("_")[0]
    return f"{PIPER_VOICES}{lang}/{region}/{name}/{quality}/{voice}{suffix}"


def assets(config: VoiceConfig, *, spare_voices: bool = True) -> list[Asset]:
    """What ``setup`` fetches. ``spare_voices=False``: only what this config needs to run."""
    model_dir = Path(config.model_dir)
    oww = model_dir / "openwakeword"
    files = [
        Asset("wakeword", oww / MELSPEC, OWW_RELEASE + MELSPEC),
        Asset("wakeword", oww / EMBEDDING, OWW_RELEASE + EMBEDDING),
        Asset("wakeword", oww / FALLBACK, OWW_RELEASE + FALLBACK),
    ]
    if config.tts_engine == "kokoro":
        model, voices = kokoro_files(model_dir, config.profile)
        files += [
            Asset("tts", model, KOKORO_RELEASE + model.name),
            Asset("tts", voices, KOKORO_RELEASE + KOKORO_VOICES),
        ]
    else:
        # The configured voice plus a male and a female one, so "use a female voice" works
        # offline (Kokoro keeps every voice in its one voices file).
        wanted = [config.tts_voice]
        if spare_voices:
            wanted += [DEFAULTS[("piper", "male")], DEFAULTS[("piper", "female")]]
        for voice in dict.fromkeys(wanted):
            model, meta = piper_files(model_dir, voice)
            files += [
                Asset("tts", model, piper_url(voice, ".onnx")),
                Asset("tts", meta, piper_url(voice, ".onnx.json")),
            ]
    return files


def whisper_present(config: VoiceConfig) -> bool:
    """Whether the Hugging Face cache holds the model, checked on disk only.

    Importing faster-whisper (CTranslate2, PyAV, tokenizers) takes seconds on a cold Windows
    disk, so the check must not need it.
    """
    from voice.stt import whisper_root

    root = whisper_root(Path(config.model_dir))
    repo = f"models--Systran--faster-whisper-{config.stt_model}"
    return any((root / repo / "snapshots").glob("*/model.bin"))


def missing(config: VoiceConfig) -> list[str]:
    """Human-readable names of what isn't downloaded yet."""
    names = [a.path.name for a in assets(config, spare_voices=False) if not a.path.exists()]
    if not whisper_present(config):
        names.insert(0, f"whisper-{config.stt_model}")
    return names


def _download(url: str, target: Path, out: Callable[[str], object]) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_name(target.name + ".part")
    try:
        with httpx.stream("GET", url, follow_redirects=True, timeout=60) as response:
            response.raise_for_status()
            total = int(response.headers.get("content-length") or 0)
            done = 0
            last = -10
            with partial.open("wb") as handle:
                for chunk in response.iter_bytes(1 << 20):
                    handle.write(chunk)
                    done += len(chunk)
                    percent = done * 100 // total if total else 0
                    if total and percent >= last + 10:
                        out(f"  {target.name}: {percent}%")
                        last = percent
        if total and done != total:
            partial.unlink(missing_ok=True)
            raise OSError(f"{target.name}: download incomplete ({done}/{total} bytes)")
    except BaseException:
        partial.unlink(missing_ok=True)
        raise
    partial.replace(target)


def setup(
    config: VoiceConfig, *, only: set[str] | None = None, out: Callable[[str], object] = print
) -> int:
    """Download what's missing for ``config``. Returns a process exit code."""
    failures = 0
    if only is None or "stt" in only:
        if whisper_present(config):
            out(f"whisper-{config.stt_model}: present")
        else:
            from faster_whisper.utils import download_model

            from voice.stt import whisper_root

            out(f"whisper-{config.stt_model}: downloading from Hugging Face …")
            try:
                download_model(
                    config.stt_model, cache_dir=str(whisper_root(Path(config.model_dir)))
                )
                out(f"whisper-{config.stt_model}: done")
            except Exception as exc:
                failures += 1
                out(f"whisper-{config.stt_model}: FAILED ({exc})")
    for asset in assets(config):
        if only is not None and asset.group not in only:
            continue
        if asset.path.exists():
            out(f"{asset.path.name}: present")
            continue
        out(f"{asset.path.name}: downloading …")
        try:
            _download(asset.url, asset.path, out)
        except (httpx.HTTPError, OSError) as exc:
            failures += 1
            out(f"{asset.path.name}: FAILED ({exc})")
    out("All voice models are ready." if not failures else f"{failures} download(s) failed.")
    return 1 if failures else 0
