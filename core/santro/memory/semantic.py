"""Semantic memory: a LanceDB vector table of semantic facts and ingested document chunks.

LanceDB's Python API is synchronous, so every call runs in a worker thread, with writes
serialised. Each embedding model gets its own table (``memories_<model>``), so switching profiles
never mixes vector spaces; facts are re-indexed into a new table on demand.
"""

from __future__ import annotations

import asyncio
import re
import threading
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

import structlog

from santro.api.schemas import format_ts, utcnow
from santro.memory.embeddings import Embedder

log = structlog.get_logger(__name__)

Kind = Literal["fact", "chunk"]
DEFAULT_K = 6


@dataclass(frozen=True, slots=True)
class IndexItem:
    id: str
    kind: Kind
    text: str
    source: str
    source_ref: str | None = None
    content_hash: str = ""


@dataclass(frozen=True, slots=True)
class MemoryHit:
    id: str
    kind: Kind
    text: str
    source: str
    source_ref: str | None
    score: float
    """Cosine similarity, 1.0 = identical."""


def _table_name(model: str) -> str:
    return "memories_" + re.sub(r"[^a-z0-9]+", "_", model.lower()).strip("_")


def _quote(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


class SemanticIndex:
    def __init__(self, path: Path, embedder: Embedder) -> None:
        self._path = path
        self.embedder = embedder
        self._db: Any = None
        self._tables: dict[str, Any] = {}
        self._write_lock = asyncio.Lock()
        self._table_lock = threading.Lock()

    # ------------------------------------------------------------------ plumbing

    def _connect(self) -> Any:
        if self._db is None:
            import lancedb

            self._path.mkdir(parents=True, exist_ok=True)
            self._db = lancedb.connect(str(self._path))
        return self._db

    def _table(self, model: str, dims: int | None) -> Any | None:
        """Open (or, given ``dims``, create) the table for ``model``.

        Runs on worker threads (reads and the writer at once), so it is atomic: a reader that
        opened the table while it was being created used to cache a handle that never saw the
        later writes, and recall silently missed new facts.
        """
        with self._table_lock:
            name = _table_name(model)
            if name in self._tables:
                return self._tables[name]
            db = self._connect()
            if name in db.list_tables().tables:
                table = db.open_table(name)
            elif dims is None:
                return None
            else:
                import pyarrow as pa  # type: ignore[import-untyped]

                schema = pa.schema(
                    [
                        pa.field("id", pa.string()),
                        pa.field("kind", pa.string()),
                        pa.field("text", pa.string()),
                        pa.field("source", pa.string()),
                        pa.field("source_ref", pa.string()),
                        pa.field("content_hash", pa.string()),
                        pa.field("updated_at", pa.string()),
                        pa.field("vector", pa.list_(pa.float32(), dims)),
                    ]
                )
                table = db.create_table(name, schema=schema)
            self._tables[name] = table
            return table

    # ------------------------------------------------------------------ writes

    async def upsert(self, items: Sequence[IndexItem]) -> int:
        if not items:
            return 0
        vectors = await self.embedder.embed([i.text for i in items])
        return await self.upsert_vectors(items, vectors)

    async def upsert_vectors(
        self, items: Sequence[IndexItem], vectors: Sequence[Sequence[float]]
    ) -> int:
        if not items:
            return 0
        model = self.embedder.model
        now = format_ts(utcnow())
        rows = [
            {
                "id": item.id,
                "kind": item.kind,
                "text": item.text,
                "source": item.source,
                "source_ref": item.source_ref or "",
                "content_hash": item.content_hash,
                "updated_at": now,
                "vector": [float(v) for v in vector],
            }
            for item, vector in zip(items, vectors, strict=True)
        ]

        def write() -> None:
            table = self._table(model, len(rows[0]["vector"]))
            assert table is not None
            (
                table.merge_insert("id")
                .when_matched_update_all()
                .when_not_matched_insert_all()
                .execute(rows)
            )

        async with self._write_lock:
            await asyncio.to_thread(write)
        return len(rows)

    async def delete(self, ids: Sequence[str]) -> None:
        if ids:
            await self._delete_where("id IN (" + ", ".join(_quote(i) for i in ids) + ")")

    async def delete_source_ref(self, source_ref: str) -> None:
        await self._delete_where(f"source_ref = {_quote(source_ref)}")

    async def keep_only(self, kind: Kind, ids: Sequence[str]) -> None:
        """Delete every item of ``kind`` that isn't in ``ids``."""
        clause = f"kind = {_quote(kind)}"
        if ids:
            clause += f" AND id NOT IN ({', '.join(_quote(i) for i in ids)})"
        await self._delete_where(clause)

    async def _delete_where(self, clause: str) -> None:
        model = self.embedder.model

        def delete() -> None:
            table = self._table(model, None)
            if table is not None:
                table.delete(clause)

        async with self._write_lock:
            await asyncio.to_thread(delete)

    # ------------------------------------------------------------------ reads

    async def search(
        self,
        query: str,
        *,
        k: int = DEFAULT_K,
        min_score: float | None = None,
        kind: Kind | None = None,
    ) -> list[MemoryHit]:
        """Top-``k`` memories above ``min_score`` (default: the embedder's recall threshold)."""
        [vector] = await self.embedder.embed([query])
        return await self.search_vector(vector, k=k, min_score=min_score, kind=kind)

    async def search_vector(
        self,
        vector: Sequence[float],
        *,
        k: int = DEFAULT_K,
        min_score: float | None = None,
        kind: Kind | None = None,
    ) -> list[MemoryHit]:
        model = self.embedder.model
        threshold = self.embedder.recall_threshold if min_score is None else min_score

        def search() -> list[dict[str, Any]]:
            table = self._table(model, None)
            if table is None:
                return []
            query = table.search(list(vector)).distance_type("cosine").limit(k)
            if kind is not None:
                query = query.where(f"kind = {_quote(kind)}", prefilter=True)
            rows: list[dict[str, Any]] = query.to_list()
            return rows

        rows = await asyncio.to_thread(search)
        hits = [
            MemoryHit(
                id=str(r["id"]),
                kind=r["kind"],
                text=str(r["text"]),
                source=str(r["source"]),
                source_ref=r["source_ref"] or None,
                score=1.0 - float(r["_distance"]),
            )
            for r in rows
        ]
        return [h for h in hits if h.score >= threshold]

    async def count(self, kind: Kind | None = None) -> int:
        model = self.embedder.model

        def count() -> int:
            table = self._table(model, None)
            if table is None:
                return 0
            filter_ = f"kind = {_quote(kind)}" if kind else None
            return int(table.count_rows(filter_))

        return await asyncio.to_thread(count)

    async def hashes_for(self, source_ref: str) -> set[str]:
        model = self.embedder.model

        def read() -> set[str]:
            table = self._table(model, None)
            if table is None:
                return set()
            rows = (
                table.search()
                .where(f"source_ref = {_quote(source_ref)}")
                .select(["content_hash"])
                .limit(100_000)
                .to_list()
            )
            return {str(r["content_hash"]) for r in rows}

        return await asyncio.to_thread(read)
