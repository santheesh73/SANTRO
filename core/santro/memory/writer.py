"""Memory writer: after a run, extract durable facts with the LLM and store them.

* Profile facts upsert by key; semantic facts are deduplicated by cosine similarity > 0.9
  against existing semantic facts (the closest one is updated instead of inserting a new one).
* A secret filter runs on the user's text before extraction and on every candidate after it, so
  keys, tokens, passwords and card numbers are never stored.
* A cheap pre-filter skips the LLM call for turns that can't contain personal facts.
"""

from __future__ import annotations

import asyncio
import json
import re
from dataclasses import dataclass
from typing import Literal

import structlog

from santro.api.errors import SantroError
from santro.api.schemas import Fact
from santro.brain.context import load_prompt
from santro.brain.llm import LLMClient
from santro.memory.facts import FactStore
from santro.memory.profile import ProfileMemory, normalize_key
from santro.memory.semantic import IndexItem, SemanticIndex

log = structlog.get_logger(__name__)

DEDUPE_THRESHOLD = 0.9
MAX_CANDIDATES = 8
MAX_FACT_CHARS = 400
EXTRACT_TIMEOUT_S = 60.0

# ----------------------------------------------------------------------------- secret filter

_SECRET_PATTERNS: list[re.Pattern[str]] = [
    re.compile(r"\bsk-[A-Za-z0-9_-]{16,}"),  # OpenAI-style keys
    re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}"),  # GitHub tokens
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),  # AWS access key id
    re.compile(r"\bAIza[0-9A-Za-z_-]{30,}"),  # Google API key
    re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}"),  # Slack
    re.compile(r"\b\d{8,10}:[A-Za-z0-9_-]{30,}\b"),  # Telegram bot token
    re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{5,}"),  # JWT
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"\b[A-Fa-f0-9]{32,}\b"),  # long hex secrets
    re.compile(r"\b[A-Za-z0-9+/]{40,}={0,2}(?![A-Za-z0-9+/=])"),  # long base64 blobs
    re.compile(
        r"\b(?:password|passwd|passcode|pin|otp|one[- ]time code|secret|api[ _-]?key|token|"
        r"cvv|security code)\b\s*(?:is|=|:|was)\s*\S+",
        re.IGNORECASE,
    ),
]
_CARD = re.compile(r"\b(?:\d[ -]?){13,19}\b")


def _luhn_ok(digits: str) -> bool:
    total = 0
    for index, char in enumerate(reversed(digits)):
        value = int(char)
        if index % 2 == 1:
            value *= 2
            if value > 9:
                value -= 9
        total += value
    return total % 10 == 0


def contains_secret(text: str) -> bool:
    if any(pattern.search(text) for pattern in _SECRET_PATTERNS):
        return True
    for match in _CARD.finditer(text):
        digits = re.sub(r"\D", "", match.group(0))
        if 13 <= len(digits) <= 19 and _luhn_ok(digits):
            return True
    return False


def redact_secrets(text: str) -> str:
    redacted = text
    for pattern in _SECRET_PATTERNS:
        redacted = pattern.sub("[redacted]", redacted)

    def card(match: re.Match[str]) -> str:
        digits = re.sub(r"\D", "", match.group(0))
        return "[redacted]" if 13 <= len(digits) <= 19 and _luhn_ok(digits) else match.group(0)

    return _CARD.sub(card, redacted)


# ----------------------------------------------------------------------------- pre-filter

_PERSONAL = re.compile(
    r"\b(i|i'm|im|i am|i've|i'd|my|mine|me|myself|we|our|call me|remember)\b", re.IGNORECASE
)


def worth_extracting(user_text: str) -> bool:
    """Skip the LLM for turns with no first-person statement (most commands and questions)."""
    text = user_text.strip()
    return len(text) >= 12 and bool(_PERSONAL.search(text))


def fact_item(fact: Fact) -> IndexItem:
    return IndexItem(
        id=fact.id,
        kind="fact",
        text=fact.content,
        source=fact.source,
        source_ref=fact.source_ref,
    )


# ----------------------------------------------------------------------------- candidates


@dataclass(frozen=True, slots=True)
class Candidate:
    kind: Literal["profile", "semantic"]
    content: str
    key: str | None = None


def parse_candidates(raw: str) -> list[Candidate]:
    match = re.search(r"\{.*\}", raw, flags=re.S)
    if not match:
        return []
    try:
        data = json.loads(match.group(0))
    except json.JSONDecodeError:
        return []
    items = data.get("facts") if isinstance(data, dict) else None
    if not isinstance(items, list):
        return []
    candidates: list[Candidate] = []
    for item in items[:MAX_CANDIDATES]:
        if not isinstance(item, dict):
            continue
        content = " ".join(str(item.get("content", "")).split())[:MAX_FACT_CHARS]
        if not content:
            continue
        if item.get("kind") == "profile":
            key = normalize_key(str(item.get("key", "")))
            if key:
                candidates.append(Candidate("profile", content, key))
        elif item.get("kind") == "semantic":
            candidates.append(Candidate("semantic", content))
    return candidates


@dataclass(frozen=True, slots=True)
class WriteResult:
    op: Literal["created", "updated", "unchanged", "skipped_secret"]
    fact: Fact | None
    candidate: Candidate


class MemoryWriter:
    def __init__(
        self,
        *,
        llm: LLMClient,
        facts: FactStore,
        profile: ProfileMemory,
        index: SemanticIndex,
    ) -> None:
        self._llm = llm
        self._facts = facts
        self._profile = profile
        self._index = index
        self._lock = asyncio.Lock()
        """One pass at a time: a pass must finish indexing before the next one dedupes."""

    async def extract(
        self, user_text: str, reply: str, *, run_id: str | None = None
    ) -> list[Candidate]:
        try:
            completion = await self._llm.complete(
                [
                    {"role": "system", "content": load_prompt("memory")},
                    {
                        "role": "user",
                        "content": f"User: {redact_secrets(user_text)[:3000]}\n"
                        f"Assistant: {redact_secrets(reply)[:1500]}",
                    },
                ],
                role="main",
                json_mode=True,
                timeout_s=EXTRACT_TIMEOUT_S,
                run_id=run_id,
                temperature=0,
                max_tokens=400,
            )
        except SantroError as exc:
            log.info("memory_writer.extract_failed", reason=exc.code)
            return []
        return parse_candidates(completion.content)

    async def apply(
        self, candidates: list[Candidate], *, source_ref: str | None
    ) -> list[WriteResult]:
        results: list[WriteResult] = []
        for candidate in candidates:
            if contains_secret(candidate.content) or (
                candidate.key and contains_secret(candidate.key)
            ):
                log.warning("memory_writer.secret_dropped", kind=candidate.kind)
                results.append(WriteResult("skipped_secret", None, candidate))
                continue
            if candidate.kind == "profile" and candidate.key:
                op, fact = await self._profile.set(
                    candidate.key, candidate.content, source_ref=source_ref
                )
                results.append(WriteResult(op, fact, candidate))
                continue
            results.append(await self._apply_semantic(candidate, source_ref))
        return results

    async def _apply_semantic(self, candidate: Candidate, source_ref: str | None) -> WriteResult:
        vector: list[float] | None = None
        try:
            [vector] = await self._index.embedder.embed([candidate.content])
            nearest = await self._index.search_vector(
                vector, k=1, min_score=DEDUPE_THRESHOLD, kind="fact"
            )
        except SantroError as exc:
            log.info("memory_writer.dedupe_unavailable", reason=exc.code)
            nearest = []
        if nearest:
            existing = nearest[0]
            try:
                current = await self._facts.get(existing.id)
            except SantroError:
                current = None
            if current is not None:
                if current.content.strip().lower() == candidate.content.strip().lower():
                    return WriteResult("unchanged", current, candidate)
                updated = await self._facts.update(current.id, content=candidate.content)
                await self._index_now(updated, vector)
                return WriteResult("updated", updated, candidate)
        created = await self._facts.create(
            kind="semantic",
            content=candidate.content,
            source="memory_writer",
            source_ref=source_ref,
        )
        await self._index_now(created, vector)
        return WriteResult("created", created, candidate)

    async def _index_now(self, fact: Fact, vector: list[float] | None) -> None:
        """Index right away so later candidates in the same batch dedupe against it."""
        if vector is None:
            return
        await self._index.upsert_vectors([fact_item(fact)], [vector])

    async def process(
        self, user_text: str, reply: str, *, source_ref: str | None, run_id: str | None = None
    ) -> list[WriteResult]:
        if not worth_extracting(user_text):
            return []
        async with self._lock:
            candidates = await self.extract(user_text, reply, run_id=run_id)
            return await self.apply(candidates, source_ref=source_ref)
