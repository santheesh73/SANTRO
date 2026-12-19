"""Second check for the wake word: does the transcript really start with the wake phrase?

The trained wake-word model is deliberately loose (it must not miss you), so it also fires on
speech that merely sounds close. Whisper already transcribes every utterance, so the pipeline asks
this module whether the text starts with "hey santro" (or something that sounds like it) and
drops the utterance when it does not. Nothing is sent to the core for a false wake.
"""

from __future__ import annotations

import re
from difflib import SequenceMatcher
from pathlib import Path

GREETINGS = frozenset({"hey", "hay", "hi", "hello", "okay", "ok", "a", "eh", "ay", "hei"})
WORD = re.compile(r"[\w']+")
LEADING_NOISE = " \t\r\n,.;:!?-–—"
SEARCH_WORDS = 3
"""The phrase must begin within the first few words (a stray "uh" before it is fine)."""
NAME_MATCH = 0.6
JOINED_MATCH = 0.72


def _like(word: str, target: str, minimum: float) -> bool:
    return SequenceMatcher(None, word, target).ratio() >= minimum


def stt_prompt(wakeword: str, wakeword_dir: Path, *, verify: bool = True) -> str | None:
    """Whisper's ``initial_prompt``: the wake phrase itself, spelled the way it should come out.

    Without it the base model writes "Santro" as "Sandro", "tantrum", "intro" or "and row", which
    the phrase check then rightly cannot match. Only used when a trained model is installed
    (``hey_santro.onnx``) and the check is on; the ``hey_jarvis`` fallback needs neither.
    """
    if not verify or not (wakeword_dir / f"{wakeword}.onnx").exists():
        return None
    return " ".join(part.capitalize() for part in wakeword.split("_")) + "."


def strip_wake_phrase(text: str, wakeword: str) -> str | None:
    """The command after the wake phrase, ``""`` for the phrase alone, ``None`` if it is absent.

    *wakeword* is the model name, e.g. ``hey_santro``. Whisper may split, merge or mis-spell the
    name ("Santro", "Sandro", "heysantro"), so the match is fuzzy; the loose model upstream has
    already done the real detection.
    """
    parts = wakeword.lower().split("_")
    name = parts[-1]
    spans = [(m.group().lower().strip("'"), m.end()) for m in WORD.finditer(text)]
    for i in range(min(SEARCH_WORDS, len(spans))):
        word, end = spans[i]
        greeting = len(parts) > 1 and (word in GREETINGS or _like(word, parts[0], 0.75))
        if greeting and i + 1 < len(spans) and _like(spans[i + 1][0], name, NAME_MATCH):
            return _rest(text, spans[i + 1][1])
        if greeting and i + 2 < len(spans):  # "tan true", "and row": the name split in two
            pair = spans[i + 1][0] + spans[i + 2][0]
            if _like(pair, name, NAME_MATCH):
                return _rest(text, spans[i + 2][1])
        if _like(word, "".join(parts), JOINED_MATCH):
            return _rest(text, end)
        if _like(word, name, 0.75):
            return _rest(text, end)
    return None


def _rest(text: str, end: int) -> str:
    return text[end:].lstrip(LEADING_NOISE).strip()
