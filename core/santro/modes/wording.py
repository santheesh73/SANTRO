"""How a mode words things: its prompt overlay and its fixed-reply templates (``lines.toml``)."""

from __future__ import annotations

import tomllib
from functools import cache
from importlib import resources
from typing import Any

import structlog

from santro.modes.models import VoiceMode

log = structlog.get_logger(__name__)

MAX_OVERLAY_CHARS = 800
"""About 200 tokens: the overlay must stay small on the lite profile's 3k-token budget."""


@cache
def _builtin_overlay(name: str) -> str | None:
    folder = resources.files("santro.brain.prompts").joinpath("modes")
    path = folder.joinpath(f"{name}.md")
    return path.read_text("utf-8").strip() if path.is_file() else None


def overlay_text(mode: VoiceMode) -> str:
    """The style overlay: a built-in file name, or inline text from a custom mode."""
    raw = mode.style.overlay or ""
    text = _builtin_overlay(raw) if raw and "\n" not in raw and " " not in raw else raw.strip()
    if text is None:
        log.warning("modes.overlay_missing", mode=mode.id, overlay=raw)
        text = ""
    return text[:MAX_OVERLAY_CHARS]


@cache
def _lines() -> dict[str, dict[str, str]]:
    raw: dict[str, Any] = tomllib.loads(
        resources.files("santro.modes").joinpath("lines.toml").read_text("utf-8")
    )
    return {mode: {k: str(v) for k, v in table.items()} for mode, table in raw.items()}


def line(mode_id: str, key: str, default: str, **values: object) -> str:
    """``key``'s template for ``mode_id`` filled with ``values``, else ``default``."""
    template = _lines().get(mode_id, {}).get(key)
    if template is None:
        return default
    try:
        return template.format(**values)
    except (KeyError, IndexError, ValueError):
        log.warning("modes.line_unfilled", mode=mode_id, key=key)
        return default
