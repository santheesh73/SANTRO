"""``santro start`` / ``santro service``: run the core without keeping a terminal open.

Santro stays a plain local program, so "run at login" is one small file in the place each OS
already reads for that (nothing is installed system-wide, nothing needs admin rights):

* Windows: a hidden ``Santro.vbs`` in the user's Startup folder.
* macOS: a LaunchAgent plist.
* Linux: an XDG autostart ``.desktop`` file.

Every function takes the base folders as arguments, so tests never touch the real ones.
"""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import httpx

HOST = "127.0.0.1"
STARTUP_S = 30.0
"""How long a core may take until it answers."""
LABEL = "dev.santro.core"
Platform = Literal["windows", "macos", "linux"]


def current_platform() -> Platform:
    if sys.platform.startswith("win"):
        return "windows"
    return "macos" if sys.platform == "darwin" else "linux"


def launch_command(platform: Platform, python: Path | None = None) -> list[str]:
    """The command that runs the core. Windows uses ``pythonw`` so no console window opens."""
    exe = python or Path(sys.executable)
    if platform == "windows":
        windowless = exe.with_name("pythonw.exe")
        if windowless.exists() or python is not None:
            exe = windowless
    return [str(exe), "-m", "santro", "serve"]


@dataclass(frozen=True)
class Entry:
    """Where the autostart file lives and what goes in it."""

    path: Path
    text: str


def entry(platform: Platform, command: list[str], home: Path, appdata: Path | None = None) -> Entry:
    """The autostart file for *platform*, as data (``install`` writes it)."""
    if platform == "windows":
        base = appdata or home / "AppData" / "Roaming"
        folder = base / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"
        quoted = " ".join('""' + part + '""' for part in command)
        text = f'CreateObject("WScript.Shell").Run "{quoted}", 0, False\r\n'
        return Entry(folder / "Santro.vbs", text)
    if platform == "macos":
        args = "".join(f"    <string>{_xml(part)}</string>\n" for part in command)
        text = (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" '
            '"http://www.apple.com/DTDs/PropertyList-1.0.dtd">\n'
            '<plist version="1.0">\n<dict>\n'
            f"  <key>Label</key>\n  <string>{LABEL}</string>\n"
            f"  <key>ProgramArguments</key>\n  <array>\n{args}  </array>\n"
            "  <key>RunAtLoad</key>\n  <true/>\n"
            "  <key>KeepAlive</key>\n  <true/>\n"
            "</dict>\n</plist>\n"
        )
        return Entry(home / "Library" / "LaunchAgents" / f"{LABEL}.plist", text)
    text = (
        "[Desktop Entry]\nType=Application\nName=Santro\n"
        f"Exec={' '.join(_desktop(part) for part in command)}\n"
        "Terminal=false\nX-GNOME-Autostart-enabled=true\n"
    )
    config = Path(os.environ.get("XDG_CONFIG_HOME") or home / ".config")
    return Entry(config / "autostart" / "santro.desktop", text)


def _xml(value: str) -> str:
    return value.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _desktop(value: str) -> str:
    return f'"{value}"' if " " in value else value


def install(item: Entry) -> Path:
    item.path.parent.mkdir(parents=True, exist_ok=True)
    # newline="" keeps the CRLF the Windows script expects and adds nothing elsewhere.
    with item.path.open("w", encoding="utf-8", newline="") as handle:
        handle.write(item.text)
    return item.path


def uninstall(item: Entry) -> bool:
    """Remove the autostart file; ``False`` when there was none."""
    if not item.path.exists():
        return False
    item.path.unlink()
    return True


def installed(item: Entry) -> bool:
    return item.path.exists()


def is_running(port: int, host: str = HOST, timeout: float = 2.0) -> bool:
    """Whether Santro answers on this port (another program there doesn't count)."""
    try:
        health = httpx.get(
            f"http://{host}:{port}/api/v1/health", timeout=timeout, trust_env=False
        ).json()
    except (httpx.HTTPError, ValueError):
        return False
    return isinstance(health, dict) and "contract_version" in health


def claim_port(port: int, host: str = HOST) -> socket.socket:
    """The core's listening socket; ``OSError`` when the port is taken.

    A second core must find that out before it opens anything: starting up already expires the
    pending approvals, backs up the database and takes the microphone.
    """
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        if sys.platform != "win32":  # there it would let two programs share the port
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((host, port))
        sock.listen(128)  # requests that come during startup wait for the core
    except OSError:
        sock.close()
        raise
    return sock


def port_taken(port: int) -> bool:
    try:
        claim_port(port).close()
    except OSError:
        return True
    return False


def start_detached(command: list[str], port: int, wait_s: float = STARTUP_S) -> bool:
    """Start the core in the background and wait until it answers. ``False`` when it doesn't in
    time, or stops first."""
    flags = 0
    if sys.platform.startswith("win"):
        flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NO_WINDOW  # type: ignore[attr-defined,unused-ignore]
    process = subprocess.Popen(  # noqa: S603 - our own interpreter and a fixed argument list
        command,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=flags,
        start_new_session=not sys.platform.startswith("win"),
        close_fds=True,
    )
    deadline = time.monotonic() + wait_s
    while time.monotonic() < deadline:
        if is_running(port):
            return True
        if process.poll() is not None:
            return False
        time.sleep(0.5)
    return False
