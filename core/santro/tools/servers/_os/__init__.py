"""OS adapters for tool servers: ``windows.py``, ``macos.py``, ``linux.py``, selected at runtime
with :func:`current`. Servers keep OS-specific code here only (contract §6)."""

from __future__ import annotations

import sys
from typing import Literal

from santro.tools.servers._os.base import OsAdapter

OsName = Literal["windows", "macos", "linux"]


def current() -> OsName:
    platform: str = sys.platform  # a plain str: no per-platform narrowing, one result per OS
    if platform == "win32":
        return "windows"
    if platform == "darwin":
        return "macos"
    return "linux"


def adapter() -> OsAdapter:
    """The media/app adapter for this computer's OS."""
    name = current()
    if name == "windows":
        from santro.tools.servers._os.windows import WindowsAdapter

        return WindowsAdapter()
    if name == "macos":
        from santro.tools.servers._os.macos import MacAdapter

        return MacAdapter()
    from santro.tools.servers._os.linux import LinuxAdapter

    return LinuxAdapter()
