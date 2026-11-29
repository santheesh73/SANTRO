#!/usr/bin/env python3
"""Collect local hardware facts and recommend a Santro model profile (contract §9)."""
from __future__ import annotations

import argparse
import ctypes
import json
import os
import platform
import shutil
import subprocess
import time
import urllib.error
import urllib.request
from datetime import UTC, datetime
from pathlib import Path
from typing import Any


def command(args: list[str], timeout: float = 5.0) -> str:
    try:
        result = subprocess.run(args, capture_output=True, text=True, timeout=timeout, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return result.stdout.strip() if result.returncode == 0 else ""


def memory_gb() -> float:
    system = platform.system()
    if system == "Windows":
        class MemoryStatus(ctypes.Structure):
            _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong), ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong), ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong), ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong), ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]

        status = MemoryStatus()
        status.dwLength = ctypes.sizeof(status)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
            return round(status.ullTotalPhys / (1024**3), 1)
        return 0.0
    if system == "Darwin":
        output = command(["sysctl", "-n", "hw.memsize"])
        try:
            return round(int(output) / (1024**3), 1)
        except ValueError:
            return 0.0
    try:
        for line in Path("/proc/meminfo").read_text(encoding="ascii").splitlines():
            if line.startswith("MemTotal:"):
                return round(int(line.split()[1]) / (1024**2), 1)
    except (OSError, ValueError):
        pass
    return 0.0


def detect_gpu() -> dict[str, Any] | None:
    output = command(["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader,nounits"])
    if output:
        first = output.splitlines()[0]
        name, _, memory = first.rpartition(",")
        try:
            return {"name": name.strip(), "vram_gb": round(float(memory.strip()) / 1024, 1), "vendor": "nvidia"}
        except ValueError:
            return {"name": first.strip(), "vram_gb": 0, "vendor": "nvidia"}
    if platform.system() == "Darwin" and platform.machine().lower() in {"arm64", "aarch64"}:
        return {"name": "Apple Silicon integrated GPU", "vram_gb": 0, "vendor": "apple"}
    return None


def model_size_gb(entry: dict[str, Any]) -> float:
    size = float(entry.get("size", 0))
    return size / (1024**3)


def ollama_probe(skip: bool) -> tuple[bool, float | None, str | None]:
    if skip or shutil.which("ollama") is None:
        return False, None, None
    try:
        request = urllib.request.Request("http://127.0.0.1:11434/api/tags", timeout=2)
        with urllib.request.urlopen(request) as response:
            models = json.load(response).get("models", [])
    except (OSError, urllib.error.URLError, json.JSONDecodeError):
        return True, None, None
    if not models:
        return True, None, None
    model = min(models, key=model_size_gb).get("name")
    if not model:
        return True, None, None
    body = json.dumps({"model": model, "prompt": "Reply with one short word.", "stream": False, "options": {"num_predict": 24}}).encode()
    req = urllib.request.Request("http://127.0.0.1:11434/api/generate", data=body, headers={"Content-Type": "application/json"}, method="POST")
    started = time.perf_counter()
    try:
        with urllib.request.urlopen(req, timeout=90) as response:
            result = json.load(response)
    except (OSError, urllib.error.URLError, json.JSONDecodeError):
        return True, None, model
    elapsed = max(time.perf_counter() - started, 0.001)
    tokens = int(result.get("eval_count", 0))
    duration_ns = int(result.get("eval_duration", 0))
    tokens_per_second = tokens / (duration_ns / 1e9) if duration_ns > 0 else tokens / elapsed
    return True, round(tokens_per_second, 2), model


def recommend(gpu: dict[str, Any] | None, ram_gb: float) -> str:
    if gpu and gpu["vendor"] == "nvidia" and gpu["vram_gb"] >= 8:
        return "turbo"
    if gpu and gpu["vendor"] == "nvidia" and gpu["vram_gb"] >= 4:
        return "balanced"
    if gpu and gpu["vendor"] == "apple" and ram_gb >= 16:
        return "balanced"
    return "lite"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true", help="detect hardware without writing benchmark.json")
    parser.add_argument("--no-models", action="store_true", help="skip local Ollama inference")
    args = parser.parse_args()
    system = platform.system().lower()
    os_name = {"darwin": "macos"}.get(system, system)
    cpu = platform.processor() or platform.machine() or "unknown"
    if system == "windows":
        try:
            import winreg

            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as key:
                cpu = str(winreg.QueryValueEx(key, "ProcessorNameString")[0]).strip() or cpu
        except OSError:
            pass
    elif system == "darwin":
        cpu = command(["sysctl", "-n", "machdep.cpu.brand_string"]) or cpu
    else:
        try:
            cpu = next((line.split(":", 1)[1].strip() for line in Path("/proc/cpuinfo").read_text(errors="replace").splitlines() if line.startswith("model name")), cpu)
        except OSError:
            pass
    gpu, ram = detect_gpu(), memory_gb()
    ollama, speed, probed_model = ollama_probe(args.no_models)
    profile = recommend(gpu, ram)
    result = {
        "created_at": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
        "os": os_name,
        "os_version": platform.release(),
        "cpu": cpu,
        "cpu_cores": max(os.cpu_count() or 1, 1),
        "ram_gb": ram,
        "gpu": gpu,
        "ollama_installed": ollama,
        "ollama_tokens_per_s": speed,
        "recommended_profile": profile,
        "ollama_probe_model": probed_model,
    }
    print(json.dumps(result, indent=2))
    print(f"Recommended Santro profile: {profile}")
    if not args.dry_run:
        home = Path(os.environ.get("SANTRO_HOME", "~/.santro")).expanduser()
        home.mkdir(parents=True, exist_ok=True)
        target = home / "benchmark.json"
        target.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
        print(f"Saved benchmark to {target}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
