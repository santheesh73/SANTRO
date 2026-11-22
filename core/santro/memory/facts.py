"""Profile and semantic facts (contract ``Fact``) — the ``/memory/facts`` store.

P3 adds embeddings, dedupe and the memory writer on top; this module owns the rows and events.
"""

from __future__ import annotations

import builtins
import hashlib
from typing import Literal

from sqlalchemy.exc import IntegrityError
from sqlmodel import col, or_, select

from santro.api.errors import SantroError, not_found
from santro.api.pagination import next_cursor
from santro.api.schemas import Fact, Page, new_id, utcnow
from santro.api.schemas.models import FactKind, FactSource
from santro.bus import EventBus
from santro.bus.events import MemoryUpdatedData, MemoryUpdatedEvent
from santro.storage import Database
from santro.storage.models import FactRow

_UNSET: object = object()


def content_hash(content: str) -> str:
    return hashlib.sha256(" ".join(content.lower().split()).encode()).hexdigest()


class FactStore:
    def __init__(self, db: Database, bus: EventBus) -> None:
        self._db = db
        self._bus = bus

    async def create(
        self,
        *,
        kind: FactKind,
        content: str,
        key: str | None = None,
        source: FactSource = "user",
        source_ref: str | None = None,
    ) -> Fact:
        now = utcnow()
        row = FactRow(
            id=new_id("fct"),
            kind=kind,
            key=key,
            content=content,
            source=source,
            source_ref=source_ref,
            content_hash=content_hash(content),
            created_at=now,
            updated_at=now,
        )
        try:
            async with self._db.session() as s:
                s.add(row)
        except IntegrityError as exc:
            raise SantroError(
                "conflict", f"A profile fact with key {key!r} already exists"
            ) from exc
        fact = row.to_contract()
        self._emit("created", fact)
        return fact

    async def update(
        self, fact_id: str, *, content: str | None = None, key: str | object | None = _UNSET
    ) -> Fact:
        try:
            async with self._db.session() as s:
                row = await s.get(FactRow, fact_id)
                if row is None:
                    raise not_found("Fact", fact_id)
                if content is not None:
                    row.content = content
                    row.content_hash = content_hash(content)
                if key is not _UNSET:
                    row.key = key if isinstance(key, str) else None
                row.updated_at = utcnow()
                s.add(row)
                fact = row.to_contract()
        except IntegrityError as exc:
            raise SantroError(
                "conflict", f"A profile fact with key {key!r} already exists"
            ) from exc
        self._emit("updated", fact)
        return fact

    async def delete(self, fact_id: str) -> None:
        async with self._db.session() as s:
            row = await s.get(FactRow, fact_id)
            if row is None:
                raise not_found("Fact", fact_id)
            fact = row.to_contract()
            await s.delete(row)
        self._emit("deleted", fact)

    async def get(self, fact_id: str) -> Fact:
        async with self._db.session() as s:
            row = await s.get(FactRow, fact_id)
        if row is None:
            raise not_found("Fact", fact_id)
        return row.to_contract()

    async def list(
        self, *, limit: int, offset: int, kind: FactKind | None = None, q: str | None = None
    ) -> Page[Fact]:
        query = select(FactRow)
        if kind is not None:
            query = query.where(FactRow.kind == kind)
        if q:
            needle = f"%{q.lower()}%"
            query = query.where(
                or_(col(FactRow.content).ilike(needle), col(FactRow.key).ilike(needle))
            )
        query = (
            query.order_by(col(FactRow.updated_at).desc(), col(FactRow.id).desc())
            .offset(offset)
            .limit(limit + 1)
        )
        async with self._db.session() as s:
            rows = list((await s.exec(query)).all())
        return Page[Fact](
            items=[r.to_contract() for r in rows[:limit]],
            next_cursor=next_cursor(offset, limit, len(rows)),
        )

    async def profile_facts(self) -> builtins.list[Fact]:
        query = select(FactRow).where(FactRow.kind == "profile").order_by(col(FactRow.key))
        async with self._db.session() as s:
            return [r.to_contract() for r in (await s.exec(query)).all()]

    def _emit(self, op: Literal["created", "updated", "deleted"], fact: Fact) -> None:
        self._bus.publish(MemoryUpdatedEvent(data=MemoryUpdatedData(op=op, fact=fact)))
