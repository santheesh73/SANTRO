"""Profile memory: one fact per key (``preferred_editor = VS Code``), upserted."""

from __future__ import annotations

import re
from typing import Literal

from santro.api.schemas import Fact
from santro.api.schemas.models import FactSource
from santro.memory.facts import FactStore

MAX_KEY_LENGTH = 64

UpsertOp = Literal["created", "updated", "unchanged"]


def normalize_key(raw: str) -> str | None:
    """``"Preferred Editor"`` → ``preferred_editor``; ``None`` if nothing usable is left."""
    key = re.sub(r"[^a-z0-9]+", "_", raw.strip().lower()).strip("_")
    return key[:MAX_KEY_LENGTH] or None


class ProfileMemory:
    def __init__(self, facts: FactStore) -> None:
        self._facts = facts

    async def all(self) -> list[Fact]:
        return await self._facts.profile_facts()

    async def get(self, key: str) -> Fact | None:
        normalized = normalize_key(key)
        return next((f for f in await self.all() if f.key == normalized), None)

    async def set(
        self,
        key: str,
        content: str,
        *,
        source: FactSource = "memory_writer",
        source_ref: str | None = None,
    ) -> tuple[UpsertOp, Fact | None]:
        normalized = normalize_key(key)
        if normalized is None:
            return "unchanged", None
        existing = await self.get(normalized)
        if existing is None:
            fact = await self._facts.create(
                kind="profile",
                key=normalized,
                content=content,
                source=source,
                source_ref=source_ref,
            )
            return "created", fact
        if existing.content.strip().lower() == content.strip().lower():
            return "unchanged", existing
        return "updated", await self._facts.update(existing.id, content=content)
