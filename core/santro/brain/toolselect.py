"""Which tools to offer the model for one request.

A 4B model with every tool in its prompt (~50 definitions, ~4,700 tokens) runs out of context
and picks badly. So tools are *ranked* by how well they fit the request and the recent turns, and
offered until ``budget_tokens`` is spent. Nothing is filtered out: with a small catalog, or a
large budget, every tool is still offered.

Ranking is plain word matching (no model call): the words of a tool's name and description, plus
:data:`HINTS`, the everyday words for each server ("mail", "meeting", "song"). A match on one
tool also lifts its server's other tools, because tasks need them together (search an email, then
read it).
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from functools import lru_cache

from santro.brain.context import tools_tokens
from santro.tools.types import ToolSpec

_WORD = re.compile(r"[a-z0-9]+")
_URL = re.compile(r"\bhttps?://|\bwww\.")
_PATH = re.compile(r"~/|[a-z]:[\\/]|\b[\w-]+\.(?:txt|md|pdf|docx?|xlsx?|csv|log|py|json|zip)\b")
_REPO = re.compile(r"(?<![\w/~.])[\w-]+/[\w.-]+(?![\w/])")
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.\w+")

HINTS: dict[str, str] = {
    "apps": "app apps application program window open launch start close quit running lock desktop "
    "screen minimise link website",
    "browser": "browser web page site website online internet search google read open click form "
    "fill login screenshot news price weather flight latest look",
    "fs": "file files folder folders document documents download downloads desktop directory path "
    "readme pdf save rename move delete wipe overwrite resume",
    "github": "github repo repository issue issues bug pr prs pull pulls merge ci build builds "
    "workflow actions pipeline passing failed commit release comment",
    "google": "gmail mail email emails mails inbox unread send sent reply draft calendar meeting "
    "meetings event events schedule appointment appointments invite call free busy",
    "media": "music song songs track play pause resume next previous skip volume louder quieter "
    "mute unmute sound audio playing spotify",
    "notes": "note notes todo todos task tasks list remind reminder remember write jot done "
    "complete buy",
    "shell": "run command terminal shell git branch commit push pull status python pytest ruff "
    "test tests format install version npm uv build script",
    "web": "web search internet online look find latest news weather price who what fetch page "
    "article website site summarize summarise link",
}
"""Everyday words that point at a server, beyond what its tools' own names and descriptions say."""

ALWAYS_USEFUL = ("web.search", "web.fetch", "notes.list", "fs.search", "google.list_events")
"""Offered first when nothing in the request points anywhere ("can you help me with this?")."""

_FILLER = (
    "a an and any are as at be by can do does for from get give has have i if in into is it its "
    "me my of on one or please s santro so that the their them then this to up user want was what "
    "when with you your"
)
_STOPWORDS = frozenset(_FILLER.split())
RECENT_WEIGHT = 0.4
"""Words from earlier turns count less than the request ("delete that one" still finds notes)."""
SERVER_WEIGHT = 0.5
"""How much of its best tool's score a server's other tools get."""


def _stem(word: str) -> str:
    for suffix in ("ing", "es", "s", "ed"):
        if word.endswith(suffix) and len(word) - len(suffix) >= 3:
            return word[: -len(suffix)]
    return word


def _words(text: str) -> set[str]:
    return {_stem(w) for w in _WORD.findall(text.lower()) if w not in _STOPWORDS}


@lru_cache(maxsize=512)
def _tool_words(name: str, description: str) -> tuple[frozenset[str], frozenset[str]]:
    _, _, tool = name.partition(".")
    return frozenset(_words(tool.replace("_", " "))), frozenset(_words(description))


@lru_cache(maxsize=64)
def _hint_words(server: str) -> frozenset[str]:
    return frozenset(_words(f"{server} {HINTS.get(server, '')}"))


def shape_hints(text: str) -> set[str]:
    """Servers named by the *shape* of the request: a link, a path, an address, ``owner/repo``."""
    lowered = text.lower()
    servers: set[str] = set()
    if _URL.search(lowered):
        servers |= {"web", "browser"}
    if _PATH.search(lowered):
        servers.add("fs")
    if _EMAIL.search(lowered):
        servers.add("google")
    if not servers and _REPO.search(lowered):
        servers.add("github")
    return servers


def _score(spec: ToolSpec, words: set[str], shapes: set[str]) -> float:
    name, description = _tool_words(spec.name, spec.description)
    score = 3.0 * len(words & name) + 1.0 * len(words & description)
    score += 2.0 * len(words & _hint_words(spec.server))
    if spec.server in shapes:
        score += 4.0
    return score


def relevance(text: str, specs: Sequence[ToolSpec]) -> dict[str, float]:
    """Tool name → how well it fits *text* (0 = nothing in common)."""
    words, shapes = _words(text), shape_hints(text)
    return {spec.name: _score(spec, words, shapes) for spec in specs}


def definition_tokens(spec: ToolSpec) -> int:
    return tools_tokens([spec.to_openai()])


def select_tools(
    text: str,
    specs: Sequence[ToolSpec],
    *,
    budget_tokens: int,
    recent: Sequence[str] = (),
) -> list[ToolSpec]:
    """The best-fitting tools whose definitions fit ``budget_tokens``, in catalog order."""
    if sum(definition_tokens(s) for s in specs) <= budget_tokens:
        return list(specs)
    now = relevance(text, specs)
    earlier = relevance("\n".join(recent), specs) if recent else {}
    own = {s.name: now[s.name] + RECENT_WEIGHT * earlier.get(s.name, 0.0) for s in specs}
    best: dict[str, float] = {}
    for spec in specs:
        best[spec.server] = max(best.get(spec.server, 0.0), own[spec.name])

    def rank(spec: ToolSpec) -> tuple[float, int]:
        useful = ALWAYS_USEFUL.index(spec.name) if spec.name in ALWAYS_USEFUL else 99
        return -(own[spec.name] + SERVER_WEIGHT * best[spec.server]), useful

    chosen: set[str] = set()
    left = budget_tokens
    for spec in sorted(specs, key=rank):
        cost = definition_tokens(spec)
        if cost <= left:
            chosen.add(spec.name)
            left -= cost
    return [s for s in specs if s.name in chosen]
