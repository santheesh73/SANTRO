"""Notification store (contract ``Notification``). Delivery policy (quiet hours, channels, rate
limits) is :mod:`santro.proactive.notify`, added in P9."""

from __future__ import annotations

from sqlmodel import col, select

from santro.api.errors import not_found
from santro.api.pagination import next_cursor
from santro.api.schemas import Channel, Notification, Page, new_id, utcnow
from santro.api.schemas.models import NotificationKind, Priority
from santro.bus import EventBus
from santro.bus.events import NotificationData, NotificationEvent
from santro.storage import Database
from santro.storage.models import NotificationRow


class NotificationStore:
    def __init__(self, db: Database, bus: EventBus) -> None:
        self._db = db
        self._bus = bus

    async def create(
        self,
        *,
        kind: NotificationKind,
        title: str,
        body: str,
        priority: Priority = "normal",
        link: str | None = None,
        delivered_via: list[Channel] | None = None,
        dedupe_key: str | None = None,
    ) -> Notification | None:
        """Persist and broadcast. Returns ``None`` if ``dedupe_key`` was already seen."""
        async with self._db.session() as s:
            if dedupe_key is not None:
                query = select(NotificationRow.id).where(NotificationRow.dedupe_key == dedupe_key)
                if (await s.exec(query)).first() is not None:
                    return None
            row = NotificationRow(
                id=new_id("ntf"),
                kind=kind,
                title=title,
                body=body,
                priority=priority,
                link=link,
                created_at=utcnow(),
                read=False,
                delivered_via=list(delivered_via or ["app"]),
                dedupe_key=dedupe_key,
            )
            s.add(row)
        notification = row.to_contract()
        self._bus.publish(NotificationEvent(data=NotificationData(notification=notification)))
        return notification

    async def mark_read(self, notification_id: str) -> Notification:
        async with self._db.session() as s:
            row = await s.get(NotificationRow, notification_id)
            if row is None:
                raise not_found("Notification", notification_id)
            row.read = True
            s.add(row)
            return row.to_contract()

    async def list(
        self, *, limit: int, offset: int, unread: bool | None = None
    ) -> Page[Notification]:
        query = select(NotificationRow)
        if unread is not None:
            query = query.where(NotificationRow.read == (not unread))
        query = (
            query.order_by(col(NotificationRow.created_at).desc(), col(NotificationRow.id).desc())
            .offset(offset)
            .limit(limit + 1)
        )
        async with self._db.session() as s:
            rows = list((await s.exec(query)).all())
        return Page[Notification](
            items=[r.to_contract() for r in rows[:limit]],
            next_cursor=next_cursor(offset, limit, len(rows)),
        )
