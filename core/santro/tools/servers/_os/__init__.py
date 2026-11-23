"""OS adapters for tool servers: ``windows.py``, ``macos.py``, ``linux.py``, selected at runtime
with :func:`current`. Servers keep OS-specific code here only (contract §6)."""

from __future__ import annotations

import sys
from typing import Literal

OsName = Literal["windows", "macos", "linux"]


def current() -> OsName:
    if sys.platform == "win32":
        return "windows"
    if sys.platform == "darwin":
        return "macos"
    return "linux"
