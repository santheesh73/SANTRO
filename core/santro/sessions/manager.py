"""Sessions and messages (SQLite-backed)."""

from __future__ import annotations

import builtins
from typing import Literal

from pydantic import JsonValue
from sqlmodel import col, func, select

from santro.api.errors import not_found
from santro.api.pagination import next_cursor
from santro.api.schemas import Channel, Message, MessageMeta, Page, Session, new_id, utcnow
from santro.bus import EventBus
from santro.bus.events import SessionUpdatedData, SessionUpdatedEvent
from santro.storage import Database
from santro.storage.models import MessageRow, SessionRow

DEFAULT_TITLE = "New chat"

MessageRole = Literal["user", "assistant", "system", "tool"]


class SessionManager:
    def __init__(self, db: Database, bus: EventBus) -> None:
        self._db = db
        self._bus = bus

    async def create(self, title: str | None = None, channel: Channel | None = None) -> Session:
        now = utcnow()
        row = SessionRow(
            id=new_id("ses"),
            title=title or DEFAULT_TITLE,
            channel=channel or "app",
            created_at=now,
            updated_at=now,
        )
        async with self._db.session() as s:
            s.add(row)
        return row.to_contract()

    async def get(self, session_id: str) -> Session:
        async with self._db.session() as s:
            row = await s.get(SessionRow, session_id)
        if row is None:
            raise not_found("Session", session_id)
        return row.to_contract()

    async def exists(self, session_id: str) -> bool:
        async with self._db.session() as s:
            return await s.get(SessionRow, session_id) is not None

    async def list(self, limit: int, offset: int) -> Page[Session]:
        query = (
            select(SessionRow)
            .order_by(col(SessionRow.updated_at).desc(), col(SessionRow.id).desc())
            .offset(offset)
            .limit(limit + 1)
        )
        async with self._db.session() as s:
            rows = list((await s.exec(query)).all())
        return Page[Session](
            items=[r.to_contract() for r in rows[:limit]],
            next_cursor=next_cursor(offset, limit, len(rows)),
        )

    async def update(self, session_id: str, *, title: str) -> Session:
        async with self._db.session() as s:
            row = await s.get(SessionRow, session_id)
            if row is None:
                raise not_found("Session", session_id)
            row.title = title
            row.updated_at = utcnow()
            s.add(row)
            session = row.to_contract()
        self._bus.publish(
            SessionUpdatedEvent(session_id=session.id, data=SessionUpdatedData(session=session))
        )
        return session

    async def delete(self, session_id: str) -> None:
        async with self._db.session() as s:
            row = await s.get(SessionRow, session_id)
            if row is None:
                raise not_found("Session", session_id)
            await s.delete(row)

    async def find_or_create(self, title: str, channel: Channel) -> Session:
        query = (
            select(SessionRow)
            .where(SessionRow.title == title, SessionRow.channel == channel)
            .order_by(col(SessionRow.created_at))
            .limit(1)
        )
        async with self._db.session() as s:
            row = (await s.exec(query)).first()
        if row is not None:
            return row.to_contract()
        return await self.create(title, channel)

    # ------------------------------------------------------------------ messages

    async def add_message(
        self,
        session_id: str,
        *,
        role: MessageRole,
        content: str,
        run_id: str | None = None,
        meta: MessageMeta | None = None,
        message_id: str | None = None,
    ) -> Message:
        now = utcnow()
        row = MessageRow(
            id=message_id or new_id("msg"),
            session_id=session_id,
            role=role,
            content=content,
            run_id=run_id,
            created_at=now,
            meta=(meta or MessageMeta()).model_dump(mode="json"),
        )
        async with self._db.session() as s:
            session = await s.get(SessionRow, session_id)
            if session is None:
                raise not_found("Session", session_id)
            session.message_count += 1
            session.updated_at = now
            s.add(session)
            s.add(row)
        return row.to_contract()

    async def list_messages(self, session_id: str, limit: int, offset: int) -> Page[Message]:
        await self.get(session_id)
        query = (
            select(MessageRow)
            .where(MessageRow.session_id == session_id)
            .order_by(col(MessageRow.created_at), col(MessageRow.id))
            .offset(offset)
            .limit(limit + 1)
        )
        async with self._db.session() as s:
            rows = list((await s.exec(query)).all())
        return Page[Message](
            items=[r.to_contract() for r in rows[:limit]],
            next_cursor=next_cursor(offset, limit, len(rows)),
        )

    async def recent_messages(self, session_id: str, limit: int) -> builtins.list[Message]:
        """Last ``limit`` messages, oldest first (for prompt context)."""
        query = (
            select(MessageRow)
            .where(MessageRow.session_id == session_id)
            .order_by(col(MessageRow.created_at).desc(), col(MessageRow.id).desc())
            .limit(limit)
        )
        async with self._db.session() as s:
            rows = list((await s.exec(query)).all())
        return [r.to_contract() for r in reversed(rows)]

    async def count(self) -> int:
        async with self._db.session() as s:
            return int((await s.exec(select(func.count()).select_from(SessionRow))).one())


def meta_with(meta: MessageMeta, **extra: JsonValue) -> MessageMeta:
    """Copy ``meta`` with extra keys (``MessageMeta`` allows extras)."""
    return MessageMeta.model_validate({**meta.model_dump(), **extra})
