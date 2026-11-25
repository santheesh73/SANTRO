"""Console output that survives Windows code pages."""

from __future__ import annotations

import sys


def utf8_stdio() -> None:
    """Make stdout/stderr UTF-8 so ✓ / ✗ / → never crash a command.

    On Windows, output that is piped or redirected (CI, ``> file``, another program) defaults to
    a legacy code page such as cp1252, which can't encode those symbols.
    """
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        encoding = (getattr(stream, "encoding", None) or "").lower().replace("-", "")
        if reconfigure is not None and encoding != "utf8":
            reconfigure(encoding="utf-8", errors="replace")
