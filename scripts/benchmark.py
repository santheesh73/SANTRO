#!/usr/bin/env python3
"""Detect this PC's hardware, time a local model, and recommend a Santro profile (contract §9).

    uv run python scripts/benchmark.py             # writes SANTRO_HOME/benchmark.json
    uv run python scripts/benchmark.py --dry-run   # print only
    uv run python scripts/benchmark.py --no-models # skip the Ollama speed test
    uv run python scripts/benchmark.py --models    # print the Ollama models Santro will use

Profile rule (§9): NVIDIA ≥ 8 GB VRAM → turbo; NVIDIA 4–7 GB or Apple Silicon ≥ 16 GB RAM →
balanced; anything else → lite. The core reads ``benchmark.json`` at startup unless ``profile`` is
set in ``santro.toml``.
"""

from __future__ import annotations

import argparse
import contextlib
import ctypes
import json
import os
import platform
import shutil
import subprocess
import sys
import time
import tomllib
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

OLLAMA = "http://127.0.0.1:11434"
PROMPT = "Reply with one short word."


def command(args: list[str], timeout: float = 5.0) -> str:
    """stdout of a fixed system tool, or "" if it's missing or fails."""
    try:
        result = subprocess.run(  # noqa: S603 - fixed tool names, no user input
            args, capture_output=True, text=True, timeout=timeout, check=False
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return result.stdout.strip() if result.returncode == 0 else ""


def _windows_memory_gb() -> float:
    if sys.platform == "win32":

        class MemoryStatus(ctypes.Structure):
            _fields_ = [
                ("dwLength", ctypes.c_ulong),
                ("dwMemoryLoad", ctypes.c_ulong),
                ("ullTotalPhys", ctypes.c_ulonglong),
                ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong),
                ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong),
                ("ullAvailVirtual", ctypes.c_ulonglong),
                ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
            ]

        status = MemoryStatus()
        status.dwLength = ctypes.sizeof(status)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
            return round(float(status.ullTotalPhys) / 1024**3, 1)
    return 0.0


def memory_gb() -> float:
    system = platform.system()
    if system == "Windows":
        return _windows_memory_gb()
    if system == "Darwin":
        try:
            return round(int(command(["sysctl", "-n", "hw.memsize"])) / 1024**3, 1)
        except ValueError:
            return 0.0
    try:
        for line in Path("/proc/meminfo").read_text(encoding="ascii").splitlines():
            if line.startswith("MemTotal:"):
                return round(int(line.split()[1]) / 1024**2, 1)
    except (OSError, ValueError):
        pass
    return 0.0


def detect_gpu() -> dict[str, Any] | None:
    output = command(
        ["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader,nounits"]
    )
    if output:
        first = output.splitlines()[0]
        name, _, memory = first.rpartition(",")
        try:
            vram = round(float(memory.strip()) / 1024, 1)
        except ValueError:
            return {"name": first.strip(), "vram_gb": 0, "vendor": "nvidia"}
        return {"name": name.strip(), "vram_gb": vram, "vendor": "nvidia"}
    if platform.system() == "Darwin" and platform.machine().lower() in {"arm64", "aarch64"}:
        return {"name": "Apple Silicon integrated GPU", "vram_gb": 0, "vendor": "apple"}
    return None


def cpu_name() -> str:
    fallback = platform.processor() or platform.machine() or "unknown"
    if sys.platform == "win32":
        import winreg

        with contextlib.suppress(OSError):
            # pragma: allowlist nextline secret
            key_path = r"HARDWARE\DESCRIPTION\System\CentralProcessor\0"
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, key_path) as key:
                return str(winreg.QueryValueEx(key, "ProcessorNameString")[0]).strip() or fallback
        return fallback
    if sys.platform == "darwin":
        return command(["sysctl", "-n", "machdep.cpu.brand_string"]) or fallback
    with contextlib.suppress(OSError):
        for line in Path("/proc/cpuinfo").read_text(errors="replace").splitlines():
            if line.startswith("model name"):
                return line.split(":", 1)[1].strip()
    return fallback


def ollama_probe(skip: bool) -> tuple[bool, float | None, str | None]:
    """(installed, tokens/s with the smallest pulled model, that model)."""
    installed = shutil.which("ollama") is not None
    if skip or not installed:
        return installed, None, None
    try:
        with httpx.Client(timeout=2, trust_env=False) as http:  # Ollama is always local
            models = http.get(f"{OLLAMA}/api/tags").json().get("models", [])
    except (httpx.HTTPError, ValueError):
        return True, None, None
    named = [m for m in models if m.get("name")]
    if not named:
        return True, None, None
    model = str(min(named, key=lambda m: float(m.get("size", 0)))["name"])
    body = {"model": model, "prompt": PROMPT, "stream": False, "options": {"num_predict": 24}}
    started = time.perf_counter()
    try:
        with httpx.Client(timeout=90, trust_env=False) as http:
            result = http.post(f"{OLLAMA}/api/generate", json=body).json()
    except (httpx.HTTPError, ValueError):
        return True, None, model
    elapsed = max(time.perf_counter() - started, 0.001)
    tokens = int(result.get("eval_count", 0))
    duration_ns = int(result.get("eval_duration", 0))
    speed = tokens / (duration_ns / 1e9) if duration_ns > 0 else tokens / elapsed
    return True, round(speed, 2), model


# Contract §10: the Ollama models of each profile ("rules" means no router model).
PROFILE_MODELS: dict[str, dict[str, str]] = {
    "turbo": {"main": "qwen3:14b", "router": "qwen3:1.7b", "embed": "bge-m3"},
    "balanced": {"main": "qwen3:8b", "router": "qwen3:1.7b", "embed": "bge-m3"},
    "lite": {"main": "qwen3:4b-instruct", "router": "rules", "embed": "nomic-embed-text"},
}


def santro_home() -> Path:
    return Path(os.environ.get("SANTRO_HOME") or "~/.santro").expanduser()


def models_to_pull(home: Path) -> tuple[str, list[str]]:
    """(profile, Ollama models) the core will use: ``profile`` and ``[models]`` from santro.toml
    win, then benchmark.json's recommendation, then lite (the core's own order)."""
    config: dict[str, Any] = {}
    with contextlib.suppress(OSError, tomllib.TOMLDecodeError):
        config = tomllib.loads((home / "santro.toml").read_text(encoding="utf-8"))
    profile = config.get("profile")
    if profile not in PROFILE_MODELS:
        profile = "lite"
        with contextlib.suppress(OSError, ValueError):
            recommended = json.loads((home / "benchmark.json").read_text(encoding="utf-8"))
            if recommended.get("recommended_profile") in PROFILE_MODELS:
                profile = recommended["recommended_profile"]
    chosen = dict(PROFILE_MODELS[profile])
    overrides = config.get("models")
    if isinstance(overrides, dict):
        chosen.update({k: str(v) for k, v in overrides.items() if k in chosen and v})
    names = [chosen[role] for role in ("main", "router", "embed") if chosen[role] != "rules"]
    return profile, list(dict.fromkeys(names))


def recommend(gpu: dict[str, Any] | None, ram_gb: float) -> str:
    if gpu and gpu["vendor"] == "nvidia" and gpu["vram_gb"] >= 8:
        return "turbo"
    if gpu and gpu["vendor"] == "nvidia" and gpu["vram_gb"] >= 4:
        return "balanced"
    if gpu and gpu["vendor"] == "apple" and ram_gb >= 16:
        return "balanced"
    return "lite"


def collect(no_models: bool) -> tuple[dict[str, Any], str | None]:
    system = platform.system().lower()
    gpu, ram = detect_gpu(), memory_gb()
    installed, speed, model = ollama_probe(no_models)
    result = {
        "created_at": datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z"),
        "os": {"darwin": "macos"}.get(system, system),
        "os_version": platform.release(),
        "cpu": cpu_name(),
        "cpu_cores": max(os.cpu_count() or 1, 1),
        "ram_gb": ram,
        "gpu": gpu,
        "ollama_installed": installed,
        "ollama_tokens_per_s": speed,
        "recommended_profile": recommend(gpu, ram),
    }
    return result, model


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "--dry-run", action="store_true", help="print the result without writing benchmark.json"
    )
    parser.add_argument("--no-models", action="store_true", help="skip the Ollama speed test")
    parser.add_argument(
        "--models",
        action="store_true",
        help="print the Ollama models for the configured or recommended profile, one per line",
    )
    args = parser.parse_args(argv)
    if args.models:
        _profile, names = models_to_pull(santro_home())
        print("\n".join(names))
        return 0
    result, model = collect(args.no_models)
    print(json.dumps(result, indent=2))
    if model:
        print(f"Timed with {model}: {result['ollama_tokens_per_s']} tokens/s")
    print(f"Recommended Santro profile: {result['recommended_profile']}")
    if not args.dry_run:
        home = santro_home()
        home.mkdir(parents=True, exist_ok=True)
        target = home / "benchmark.json"
        target.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
        print(f"Saved {target}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
