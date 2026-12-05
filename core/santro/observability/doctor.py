"""``santro doctor``: a startup self-check you can run any time (the core needn't be running).

Each check returns ``ok``, ``warn`` (optional or degraded, Santro still works) or ``fail``
(something you need is broken) plus the exact fix. Checks are read-only except the keyring probe,
which writes and deletes one throwaway entry.
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import os
import shutil
import socket
import sqlite3
import stat
import subprocess
import sys
import time
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass
from typing import Literal

import httpx

from santro.api.schemas import Settings
from santro.brain.llm import model_pulled, ollama_models
from santro.config import CoreEnv, SantroPaths, SettingsError, SettingsStore
from santro.config.profiles import ROUTER_RULES_ONLY
from santro.config.secrets import KEYRING_SERVICE
from santro.observability.logging import configure_logging

Status = Literal["ok", "warn", "fail"]

CORE_HOST = "127.0.0.1"
CORE_PORT = 7777
CHECK_TIMEOUT_S = 30.0
MIN_FREE_GB = 2.0
KEYRING_PROBE = "doctor-probe"


@dataclass(frozen=True, slots=True)
class Check:
    name: str
    status: Status
    detail: str
    fix: str | None = None


@dataclass
class DoctorContext:
    paths: SantroPaths
    env: CoreEnv
    settings: Settings | None = None


CheckFn = Callable[[DoctorContext], Awaitable[Check]]


# ----------------------------------------------------------------------------- checks


async def check_home(ctx: DoctorContext) -> Check:
    home = ctx.paths.home
    if not home.is_dir():
        return Check("home", "fail", f"{home} doesn't exist", "Run `santro init`.")
    probe = home / ".doctor-write-test"
    try:
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
    except OSError as exc:
        return Check(
            "home", "fail", f"{home} isn't writable ({exc.strerror})", "Fix its permissions."
        )
    free_gb = shutil.disk_usage(home).free / 1e9
    if free_gb < MIN_FREE_GB:
        return Check("home", "warn", f"{home}: only {free_gb:.1f} GB free", "Free some disk space.")
    return Check("home", "ok", f"{home} ({free_gb:.0f} GB free)")


async def check_settings(ctx: DoctorContext) -> Check:
    try:
        ctx.settings = SettingsStore(ctx.paths).load()
    except SettingsError as exc:
        return Check("settings", "fail", str(exc), f"Fix {ctx.paths.config_file}.")
    settings = ctx.settings
    note = "" if ctx.paths.benchmark.is_file() else " (no benchmark.json)"
    detail = f"profile {settings.profile}{note}, main model {settings.models.main}"
    if note:
        return Check(
            "settings",
            "warn",
            detail,
            "Run `uv run python scripts/benchmark.py` to pick a profile for this PC; until then "
            "Santro uses `lite`.",
        )
    return Check("settings", "ok", detail)


def _quick_check(path: str) -> str:
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        row = conn.execute("PRAGMA quick_check").fetchone()
        return str(row[0]) if row else "no answer"
    finally:
        conn.close()


async def check_database(ctx: DoctorContext) -> Check:
    db = ctx.paths.db
    if not db.is_file():
        return Check("database", "warn", "not created yet", "Run `santro init` (or start Santro).")
    try:
        result = await asyncio.to_thread(_quick_check, db.as_posix())
    except sqlite3.Error as exc:
        return Check("database", "fail", f"can't open {db}: {exc}", _restore_hint(ctx))
    if result != "ok":
        return Check("database", "fail", f"integrity check: {result}", _restore_hint(ctx))
    backups = sorted(ctx.paths.backups.glob("santro-*.db"))
    return Check("database", "ok", f"{db.name} healthy, {len(backups)} backup(s)")


def _restore_hint(ctx: DoctorContext) -> str:
    return (
        f"Stop Santro and copy the newest file in {ctx.paths.backups} over {ctx.paths.db} "
        "(delete santro.db-wal and santro.db-shm too)."
    )


async def check_ollama(ctx: DoctorContext) -> Check:
    url = ctx.env.ollama_url
    try:
        pulled = await ollama_models(url)
    except httpx.HTTPError:
        return Check(
            "ollama",
            "fail",
            f"not reachable at {url}",
            "Install Ollama from https://ollama.com and start it (`ollama serve`).",
        )
    settings = ctx.settings
    if settings is None:
        return Check("ollama", "ok", f"running at {url} ({len(pulled)} models)")
    models = settings.models
    wanted = [models.main, models.embed]
    if models.router != ROUTER_RULES_ONLY:
        wanted.insert(1, models.router)
    missing = [m for m in dict.fromkeys(wanted) if not model_pulled(m, pulled)]
    if missing:
        return Check(
            "models",
            "fail",
            "not pulled: " + ", ".join(missing),
            " && ".join(f"ollama pull {m}" for m in missing),
        )
    return Check("models", "ok", "pulled: " + ", ".join(dict.fromkeys(wanted)))


async def check_keyring(ctx: DoctorContext) -> Check:
    def probe() -> None:
        import keyring

        value = f"probe-{time.time_ns()}"
        keyring.set_password(KEYRING_SERVICE, KEYRING_PROBE, value)
        try:
            if keyring.get_password(KEYRING_SERVICE, KEYRING_PROBE) != value:
                raise RuntimeError("read back a different value")
        finally:
            keyring.delete_password(KEYRING_SERVICE, KEYRING_PROBE)

    try:
        await asyncio.to_thread(probe)
    except Exception as exc:
        return Check(
            "keyring",
            "fail",
            f"can't store secrets: {type(exc).__name__}: {str(exc)[:160]}",
            "On Linux, install and unlock a Secret Service keyring (GNOME Keyring or KWallet). "
            "GitHub and Google sign-in need it.",
        )
    import keyring

    return Check("keyring", "ok", f"works ({type(keyring.get_keyring()).__name__})")


def _port_free(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        try:
            sock.bind((host, port))
        except OSError:
            return False
        return True


async def check_port(ctx: DoctorContext) -> Check:
    if await asyncio.to_thread(_port_free, CORE_HOST, CORE_PORT):
        return Check("port", "ok", f"{CORE_HOST}:{CORE_PORT} is free")
    try:
        async with httpx.AsyncClient(timeout=2, trust_env=False) as http:
            response = await http.get(f"http://{CORE_HOST}:{CORE_PORT}/api/v1/health")
        health = response.json()
        if response.status_code == 200 and "contract_version" in health:
            return Check(
                "port",
                "ok",
                f"{CORE_PORT} is Santro itself (v{health.get('version')}, {health.get('status')})",
            )
    except (httpx.HTTPError, ValueError):
        pass
    return Check(
        "port",
        "fail",
        f"{CORE_HOST}:{CORE_PORT} is used by another program",
        "Close that program; Santro and the app expect port 7777.",
    )


def _list_devices() -> dict[str, list[dict[str, object]]]:
    """Ask a separate process, so a broken audio driver can't hang or crash this one."""
    completed = subprocess.run(
        [sys.executable, "-m", "voice", "devices"],
        capture_output=True,
        text=True,
        timeout=CHECK_TIMEOUT_S - 5,
        check=False,
    )
    if completed.returncode != 0:
        tail = (completed.stderr or completed.stdout).strip().splitlines()[-1:] or ["no output"]
        raise RuntimeError(tail[0][:200])
    devices: dict[str, list[dict[str, object]]] = json.loads(completed.stdout)
    return devices


async def check_microphone(ctx: DoctorContext) -> Check:
    missing = [m for m in ("sounddevice", "onnxruntime", "zmq") if not importlib.util.find_spec(m)]
    if missing:
        return Check(
            "microphone",
            "warn",
            "voice isn't installed (optional)",
            "`uv sync --extra voice`, then `uv run python -m voice setup`.",
        )
    try:
        devices = await asyncio.to_thread(_list_devices)
    except (RuntimeError, OSError, ValueError, subprocess.SubprocessError) as exc:
        detail = f"can't list audio devices: {exc}"
        if "PortAudio" in str(exc):
            return Check(
                "microphone",
                "fail",
                detail,
                "Install PortAudio (Debian/Ubuntu: `sudo apt install libportaudio2`).",
            )
        return Check("microphone", "fail", detail, _audio_fix())
    inputs = devices.get("input", [])
    if not inputs:
        return Check("microphone", "fail", "no input device found", _audio_fix())
    wanted = ctx.settings.voice.input_device if ctx.settings else None
    if wanted and not any(d.get("id") == wanted for d in inputs):
        return Check(
            "microphone",
            "fail",
            f"configured input {wanted!r} isn't connected",
            "Plug it in, or pick another one in Settings → Voice.",
        )
    default = next((d for d in inputs if d.get("default")), inputs[0])
    return Check("microphone", "ok", f"{len(inputs)} input(s), using {wanted or default['name']}")


def _audio_fix() -> str:
    return (
        "Connect a microphone and allow microphone access for your terminal or the Santro app "
        "(Windows: Settings → Privacy → Microphone; macOS: System Settings → Privacy & Security)."
    )


async def check_voice_models(ctx: DoctorContext) -> Check:
    if importlib.util.find_spec("onnxruntime") is None or ctx.settings is None:
        return Check("voice models", "warn", "skipped (voice isn't installed)")
    from santro.voice_bridge.config import voice_config
    from voice.models import missing

    absent = await asyncio.to_thread(missing, voice_config(ctx.settings, ctx.paths))
    if absent:
        return Check(
            "voice models",
            "warn",
            "missing: " + ", ".join(absent),
            "`uv run python -m voice setup`",
        )
    wake = ctx.paths.wakeword / "hey_santro.onnx"
    note = "" if wake.is_file() else " (wake word: hey jarvis until you train hey santro)"
    return Check("voice models", "ok", f"downloaded{note}")


BROAD_SIDS: dict[str, str] = {
    "S-1-1-0": "Everyone",
    "S-1-5-11": "Authenticated Users",
    "S-1-5-32-545": "Users",
    "S-1-5-7": "Anonymous",
}
"""Windows groups that would let *other* accounts on this PC read Santro's data (by SID, so the
check works whatever the Windows language)."""

_ACL_SCRIPT = (
    "(Get-Acl -LiteralPath '{path}').Access | ForEach-Object {{ "
    "$_.IdentityReference.Translate([System.Security.Principal.SecurityIdentifier]).Value "
    "+ ' ' + $_.AccessControlType }}"
)


def broad_principals(acl_lines: list[str]) -> list[str]:
    """Names of the broad groups that an ``Allow`` entry grants (from ``_ACL_SCRIPT`` output)."""
    found: list[str] = []
    for line in acl_lines:
        sid, _, kind = line.strip().partition(" ")
        name = BROAD_SIDS.get(sid)
        if name is not None and kind.strip().lower() == "allow" and name not in found:
            found.append(name)
    return found


def _windows_acl(path: str) -> list[str]:
    script = _ACL_SCRIPT.format(path=path.replace("'", "''"))
    done = subprocess.run(  # noqa: S603 - fixed program, path passed as a quoted literal
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],  # noqa: S607
        capture_output=True,
        text=True,
        timeout=20,
        check=True,
    )
    return done.stdout.splitlines()


def windows_lockdown_command(home: str) -> str:
    """The PowerShell line that limits ``home`` to you, SYSTEM and Administrators (by SID)."""
    return (
        f'icacls "{home}" /inheritance:r /grant:r "${{env:USERNAME}}:(OI)(CI)F" '
        '"*S-1-5-18:(OI)(CI)F" "*S-1-5-32-544:(OI)(CI)F"'
    )


async def check_privacy(ctx: DoctorContext) -> Check:
    """Can other accounts on this PC read ``SANTRO_HOME`` (token, database, notes)?"""
    home = ctx.paths.home
    if not home.is_dir():
        return Check("privacy", "warn", "no Santro home yet", "Run `santro init`.")
    if os.name == "nt":
        try:
            lines = await asyncio.to_thread(_windows_acl, str(home))
        except (OSError, subprocess.SubprocessError) as exc:
            return Check("privacy", "warn", f"couldn't read the folder's permissions ({exc})")
        broad = broad_principals(lines)
        if broad:
            return Check(
                "privacy",
                "warn",
                f"{home} is readable by {', '.join(broad)} (other accounts on this PC)",
                f"In PowerShell: {windows_lockdown_command(str(home))}",
            )
        return Check("privacy", "ok", f"{home} is private to your account")
    loose = [
        path.name
        for path in (home, ctx.paths.auth_token)
        if path.exists() and stat.S_IMODE(path.stat().st_mode) & 0o077
    ]
    if loose:
        return Check(
            "privacy",
            "warn",
            f"other users can open: {', '.join(loose)}",
            f"chmod 700 {home} && chmod 600 {ctx.paths.auth_token}",
        )
    return Check("privacy", "ok", f"{home} is private to your account")


CHECKS: tuple[CheckFn, ...] = (
    check_home,
    check_settings,
    check_privacy,
    check_database,
    check_ollama,
    check_keyring,
    check_port,
    check_microphone,
    check_voice_models,
)


async def _guarded(fn: CheckFn, ctx: DoctorContext) -> Check:
    name = fn.__name__.removeprefix("check_").replace("_", " ")
    try:
        async with asyncio.timeout(CHECK_TIMEOUT_S):
            return await fn(ctx)
    except TimeoutError:
        return Check(name, "fail", f"no answer within {CHECK_TIMEOUT_S:g} s")
    except Exception as exc:  # a bug in one check mustn't hide the others
        return Check(name, "fail", f"check crashed: {type(exc).__name__}: {str(exc)[:200]}")


async def run_checks(
    paths: SantroPaths, env: CoreEnv, checks: tuple[CheckFn, ...] = CHECKS
) -> list[Check]:
    """Settings first (later checks use them), then the rest concurrently."""
    ctx = DoctorContext(paths=paths, env=env)
    first = [c for c in checks if c in (check_home, check_settings)]
    rest = [c for c in checks if c not in first]
    results = [await _guarded(c, ctx) for c in first]
    results += await asyncio.gather(*(_guarded(c, ctx) for c in rest))
    return results


# ----------------------------------------------------------------------------- output

ICONS: dict[Status, str] = {"ok": "✓", "warn": "!", "fail": "✗"}


def render(results: list[Check]) -> str:
    width = max((len(c.name) for c in results), default=8) + 2
    lines = []
    for check in results:
        lines.append(f"{ICONS[check.status]} {check.name:<{width}}{check.detail}")
        if check.fix and check.status != "ok":
            lines.append(f"  {'':<{width}}→ {check.fix}")
    failed = sum(c.status == "fail" for c in results)
    warned = sum(c.status == "warn" for c in results)
    lines.append("")
    if failed:
        lines.append(f"{failed} problem(s) to fix, {warned} warning(s).")
    else:
        lines.append("All good." if not warned else f"All good ({warned} optional warning(s)).")
    return "\n".join(lines)


def main(paths: SantroPaths, env: CoreEnv, *, as_json: bool = False) -> int:
    configure_logging(None, level="warning", console=False)  # only the report on stdout
    results = asyncio.run(run_checks(paths, env))
    if as_json:
        print(json.dumps([asdict(c) for c in results], indent=2))
    else:
        print(render(results))
    return 1 if any(c.status == "fail" for c in results) else 0
