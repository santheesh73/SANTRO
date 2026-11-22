"""``/notifications`` (contract §4)."""

from __future__ import annotations

from fastapi import APIRouter

from santro.api.deps import ServicesDep
from santro.api.pagination import DEFAULT_LIMIT, LimitQuery, decode_cursor
from santro.api.schemas import Notification, Page

router = APIRouter()


@router.get("/notifications", response_model=Page[Notification], tags=["notifications"])
async def list_notifications(
    services: ServicesDep,
    unread: bool | None = None,
    limit: LimitQuery = DEFAULT_LIMIT,
    cursor: str | None = None,
) -> Page[Notification]:
    return await services.notifications.list(
        limit=limit, offset=decode_cursor(cursor), unread=unread
    )


@router.post(
    "/notifications/{notification_id}/read",
    response_model=Notification,
    tags=["notifications"],
)
async def read_notification(notification_id: str, services: ServicesDep) -> Notification:
    return await services.notifications.mark_read(notification_id)
