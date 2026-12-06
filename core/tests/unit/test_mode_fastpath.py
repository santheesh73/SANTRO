"""Voice-mode phrases on the fast path: English, Tanglish, synonyms and custom modes."""

from __future__ import annotations

import pytest

from santro.api.schemas import Settings
from santro.brain.fastpath import FastPath
from santro.config.profiles import PROFILE_MODELS

SETTINGS = Settings.model_validate(
    {"profile": "lite", "models": PROFILE_MODELS["lite"].model_dump()}
)
FP = FastPath(lambda: ["normal", "monster", "light", "work", "pirate"])

SWITCHES: list[tuple[str, str | None]] = [
    ("switch to monster mode", "monster"),
    ("monster mode", "monster"),
    ("Monster mode on", "monster"),
    ("activate beast mode", "monster"),
    ("go monster", "monster"),
    ("be a beast", "monster"),
    ("hype mode on", "monster"),
    ("monster mode on da", "monster"),
    ("monster mode podu", "monster"),
    ("power mode engaged", "monster"),
    ("light mode", "light"),
    ("switch to light mode please", "light"),
    ("sweet mode", "light"),
    ("be sweet to me", "light"),
    ("get gentle", "light"),
    ("light mode ku maaru", "light"),
    ("cute mode pannu", "light"),
    ("work mode", "work"),
    ("enter work mode", "work"),
    ("office mode on", "work"),
    ("be professional", "work"),
    ("focus mode", "work"),
    ("work mode podu", "work"),
    ("business mode now", "work"),
    ("normal mode", "normal"),
    ("back to normal", "normal"),
    ("go back to normal mode", "normal"),
    ("talk normally", "normal"),
    ("default mode", "normal"),
    ("normal mode ku maaru", "normal"),
    ("switch to pirate mode", "pirate"),
    ("next mode", None),
    ("change your mode", None),
    ("mode maathu", None),
]

QUERIES = ["what mode are you in", "which mode", "current mode", "what's your mode", "enna mode"]

NOT_MODES = [
    "switch to dark mode",  # a UI theme, not a voice mode
    "turn on airplane mode",
    "what is monster energy",
    "light the candles",
    "i have work to do",
    "open work folder",
]


@pytest.mark.parametrize(("text", "mode"), SWITCHES)
def test_mode_switch(text: str, mode: str | None) -> None:
    intent = FP.match(text, SETTINGS)
    assert intent is not None, text
    assert intent.internal == "mode_switch", (text, intent.name)
    assert intent.args.get("mode") == mode


@pytest.mark.parametrize("text", QUERIES)
def test_mode_query(text: str) -> None:
    intent = FP.match(text, SETTINGS)
    assert intent is not None and intent.internal == "mode_query", text


@pytest.mark.parametrize("text", NOT_MODES)
def test_not_a_mode_switch(text: str) -> None:
    intent = FP.match(text, SETTINGS)
    assert intent is None or intent.internal not in ("mode_switch", "mode_query"), text


def test_custom_mode_needs_to_exist() -> None:
    assert FastPath().match("switch to pirate mode", SETTINGS) is None
    assert FP.match("switch to pirate mode", SETTINGS) is not None


def test_phrase_count() -> None:
    assert len(SWITCHES) + len(QUERIES) >= 30
