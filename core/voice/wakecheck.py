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
ECHO_MATCH = 0.8
_COMMON = (
    "sandra calendar calendars country another under wonder winter hundred enter entry entire "
    "internet internal interval interest interested interesting introduce network standard "
    "contract monitor kindergarten"
)
NOT_THE_NAME = frozenset(_COMMON.split())
"""Everyday words with the same consonants that Whisper has never written for the name."""
_ENDINGS = "are her here or other their there they're three try where your"
NOT_ENDINGS = frozenset(_ENDINGS.split())
"""Words that don't end a name split in two ("and there" is not "santro", "and row" is)."""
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


def _has_core(word: str, name: str) -> bool:
    """The name's consonants after its first "s" are heard in order, with nothing in between."""
    return skeleton(name).lstrip("s") in skeleton(word)


def _split_name(first: str, second: str, name: str) -> str | None:
    """*first* + *second* if the two could be the name split in two: "and row", "tan true". The
    split must end where the name ends, so "and run" and "an attribute" are something else."""
    if first in NOT_THE_NAME or second in NOT_THE_NAME or second in NOT_ENDINGS:
        return None
    joined = first + second
    return joined if skeleton(joined).endswith(skeleton(name).lstrip("s")) else None


def _sound_score(words: str, name: str) -> float:
    """0 unless the core of the name is heard; else how much more than the name was heard."""
    if not _has_core(words, name):
        return 0.0
    target = skeleton(name)
    heard = skeleton(words)
    return max(SequenceMatcher(None, heard, goal).ratio() for goal in (target, target.lstrip("s")))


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


def strip_wake_phrase(text: str, wakeword: str, *, anywhere: bool = False) -> str | None:
    """The command after the wake phrase, ``""`` for the phrase alone, ``None`` if it is absent.

    *wakeword* is the model name, e.g. ``hey_santro``. Whisper may split, merge or mis-spell the
    name ("Santro", "Sandro", "heysantro", "and row"), so the match is fuzzy; the loose model
    upstream has already done the real detection. What must always be heard is the name's middle,
    n-t-r with nothing in between: that keeps "santa", "maestro" and "phone battery" out.

    The phrase must come within the first :data:`SEARCH_WORDS` words, or ``anywhere`` (used while
    Santro speaks, when its own words come first).
    """
    parts = wakeword.lower().split("_")
    name = parts[-1]
    spans = [(m.group().lower().strip("'"), m.end()) for m in WORD.finditer(text)]
    for i in range(len(spans) if anywhere else min(SEARCH_WORDS, len(spans))):
        word, end = spans[i]
        greeting = len(parts) > 1 and (word in GREETINGS or _like(word, parts[0], 0.75))
        if greeting and i + 1 < len(spans) and _named(spans[i + 1][0], name, NAME_MATCH):
            return _rest(text, spans[i + 1][1])
        if greeting and i + 2 < len(spans):  # "tan true", "and row": the name split in two
            joined = _split_name(spans[i + 1][0], spans[i + 2][0], name)
            if joined and _named(joined, name, NAME_MATCH):
                return _rest(text, spans[i + 2][1])
        if _named(word, "".join(parts), JOINED_MATCH, name) or _named(word, name, 0.75):
            return _rest(text, end)
    return _by_sound(text, name, spans, len(spans) if anywhere else SEARCH_WORDS)


def _named(word: str, target: str, minimum: float, name: str | None = None) -> bool:
    return (
        word not in NOT_THE_NAME
        and _has_core(word, name or target)
        and (_like(word, target, minimum))
    )


def _by_sound(text: str, name: str, spans: list[tuple[str, int]], within: int) -> str | None:
    """Fall back to how the name sounds: the best one or two of the first words."""
    best, best_end = SOUND_MATCH, -1
    for i in range(min(within, len(spans))):
        word, end = spans[i]
        candidates = [(None if word in NOT_THE_NAME else word, end)]
        if i + 1 < len(spans):
            candidates.append((_split_name(word, spans[i + 1][0], name), spans[i + 1][1]))
        for candidate, candidate_end in candidates:
            score = _sound_score(candidate, name) if candidate else 0.0
            if score >= best:
                best, best_end = score, candidate_end
    return None if best_end < 0 else _rest(text, best_end)


def _rest(text: str, end: int) -> str:
    return text[end:].lstrip(LEADING_NOISE).strip()


def is_echo(text: str, said: str) -> bool:
    """*text* is Santro's own sentence *said*, picked up by the microphone."""
    heard = [m.group().lower() for m in WORD.finditer(text)]
    spoken = {m.group().lower() for m in WORD.finditer(said)}
    return len(heard) >= 3 and sum(w in spoken for w in heard) / len(heard) >= ECHO_MATCH
