"""Namespaced persistent key/value store over the ``kv_state`` table."""

from __future__ import annotations

from typing import Any

from sqlmodel import col, select

from santro.api.schemas import utcnow
from santro.storage.db import Database
from santro.storage.models import KeyValueRow


class KeyValueStore:
    def __init__(self, db: Database, namespace: str) -> None:
        self._db = db
        self.namespace = namespace

    async def get(self, key: str, default: Any = None) -> Any:
        async with self._db.session() as s:
            row = await s.get(KeyValueRow, (self.namespace, key))
        return default if row is None else row.value

    async def set(self, key: str, value: Any) -> None:
        async with self._db.session() as s:
            row = await s.get(KeyValueRow, (self.namespace, key))
            if row is None:
                row = KeyValueRow(namespace=self.namespace, key=key, value=value)
            else:
                row.value = value
                row.updated_at = utcnow()
            s.add(row)

    async def delete(self, key: str) -> None:
        async with self._db.session() as s:
            row = await s.get(KeyValueRow, (self.namespace, key))
            if row is not None:
                await s.delete(row)

    async def keys(self, prefix: str = "") -> list[str]:
        query = select(KeyValueRow.key).where(KeyValueRow.namespace == self.namespace)
        if prefix:
            query = query.where(col(KeyValueRow.key).startswith(prefix))
        async with self._db.session() as s:
            return list((await s.exec(query)).all())
