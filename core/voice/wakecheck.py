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


SOUND_MATCH = 0.75
SKELETON_MAP = str.maketrans({"d": "t", "z": "s", "c": "s", "q": "k"})


def skeleton(text: str) -> str:
    """The consonants of *text* as they sound: "Andrew" → "ntr", "central" → "sntrl".

    Whisper base cannot spell "Santro" (it writes Sandrobe, untrub, and row, center, central), but
    it keeps the consonants in order. Vowels, h, w and y are dropped, d/t and c/s are merged, and
    repeats are collapsed.
    """
    letters = [
        c for c in text.lower().translate(SKELETON_MAP) if c.isalpha() and c not in "aeiouyhw"
    ]
    return "".join(c for i, c in enumerate(letters) if i == 0 or c != letters[i - 1])


def _is_subsequence(needle: str, haystack: str) -> bool:
    remaining = iter(haystack)
    return all(char in remaining for char in needle)


def _sound_score(words: str, name: str) -> float:
    """0 unless every consonant of the name (without its first "s") is heard in order."""
    target = skeleton(name)
    heard = skeleton(words)
    core = target.lstrip("s")
    if not heard or not _is_subsequence(core, heard):
        return 0.0
    return max(SequenceMatcher(None, heard, goal).ratio() for goal in (target, core))


def _like(word: str, target: str, minimum: float) -> bool:
    return SequenceMatcher(None, word, target).ratio() >= minimum


def stt_prompt(wakeword: str, wakeword_dir: Path, *, verify: bool = True) -> str | None:
    """Whisper's ``initial_prompt``: the wake phrase itself, spelled the way it should come out.

    Not used by the live pipeline. Tried on a real PC it made Whisper treat "Hey Santro." as text
    already said, so "hey santro, what time is it" came out as "What time is it?" (D170). Kept
    for ``python -m voice wakephrase --prompt``, to compare on another voice or model size.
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
    return _by_sound(text, name, spans)


def _by_sound(text: str, name: str, spans: list[tuple[str, int]]) -> str | None:
    """Fall back to how the name sounds: the best one or two of the first words."""
    best, best_end = SOUND_MATCH, -1
    for i in range(min(SEARCH_WORDS, len(spans))):
        for width in (1, 2):
            group = spans[i : i + width]
            if len(group) < width:
                continue
            score = _sound_score("".join(w for w, _ in group), name)
            if score >= best and (score > best or best_end < 0 or width == 2):
                best, best_end = score, group[-1][1]
    return None if best_end < 0 else _rest(text, best_end)


def _rest(text: str, end: int) -> str:
    return text[end:].lstrip(LEADING_NOISE).strip()
