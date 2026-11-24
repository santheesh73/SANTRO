"""Streamed reply tokens → speakable sentences, sent to TTS as soon as each one completes."""

from __future__ import annotations

import re

ABBREVIATIONS = frozenset(
    [
        "mr",
        "mrs",
        "ms",
        "dr",
        "prof",
        "sr",
        "jr",
        "st",
        "vs",
        "etc",
        "e.g",
        "i.e",
        "a.m",
        "p.m",
        "approx",
        "no",
        "fig",
        "inc",
        "ltd",
        "co",
    ]
)
MAX_CHARS = 220  # long run-ons are cut at a comma/space so speech starts early
_END = re.compile(r"([.!?…]+)([\"')\]]*)(\s+|$)")
_CODE_BLOCK = re.compile(r"```.*?```", re.S)
_LINK = re.compile(r"\[([^\]]+)\]\((?:https?://)?[^)]+\)")
_URL = re.compile(r"https?://\S+")
_MARKUP = re.compile(r"(\*\*|__|`|^#+\s*|^\s*[-*•]\s+|^\s*\d+\.\s+)", re.M)


def speakable(text: str) -> str:
    """Strip Markdown and links so TTS reads prose, not syntax."""
    text = _CODE_BLOCK.sub(" I've put the code in the app. ", text).replace("```", "")
    text = _LINK.sub(r"\1", text)
    text = _URL.sub("a link", text)
    text = _MARKUP.sub("", text).replace("*", "")
    return re.sub(r"\s+", " ", text).strip()


def _is_boundary(text: str, end: int) -> bool:
    """The punctuation ending at ``end`` closes a sentence (not ``Dr.`` or ``3.5``)."""
    word = re.findall(r"[\w.]+$", text[:end].rstrip(".!?…\"')]"))
    if word and word[-1].lower().rstrip(".") in ABBREVIATIONS and text[end - 1] == ".":
        return False
    return not (text[end - 1] == "." and end < len(text) and text[end].isdigit())


CODE_PLACEHOLDER = "I've put the code in the app."


class SentenceSplitter:
    def __init__(self) -> None:
        self._buffer = ""

    def feed(self, delta: str) -> list[str]:
        self._buffer += delta
        out: list[str] = []
        while (sentence := self._take()) is not None:
            if sentence:
                out.append(sentence)
        return out

    def _take(self) -> str | None:
        text = self._buffer
        lead = len(text) - len(text.lstrip())
        if text.startswith("```", lead):  # a code block is never read aloud
            close = text.find("```", lead + 3)
            if close == -1:
                return None
            self._buffer = text[close + 3 :]
            return CODE_PLACEHOLDER
        fence = text.find("```")
        region = text if fence == -1 else text[:fence]
        newline = region.find("\n")
        for match in _END.finditer(region):
            if newline != -1 and newline < match.start():
                break
            if match.group(3) == "" and fence == -1:
                continue  # punctuation at the very end: wait for what follows
            if not _is_boundary(text, match.end(2)):
                continue
            self._buffer = text[match.end() :]
            return speakable(text[: match.end()])
        if newline != -1:
            self._buffer = text[newline + 1 :]
            return speakable(region[:newline])
        if fence > 0:
            self._buffer = text[fence:]
            return speakable(region)
        if len(text) > MAX_CHARS:
            cut = max(text.rfind(", ", 0, MAX_CHARS), text.rfind(" ", 0, MAX_CHARS))
            if cut > 40:
                self._buffer = text[cut + 1 :]
                return speakable(text[: cut + 1])
        return None

    def flush(self) -> list[str]:
        out = self.feed("")
        rest, self._buffer = self._buffer, ""
        if rest.lstrip().startswith("```"):
            return [*out, CODE_PLACEHOLDER]
        text = speakable(rest)
        return [*out, text] if text else out
