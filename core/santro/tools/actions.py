"""The action audit log: every tool call, its tier, outcome and timing (contract ``Action``)."""

from __future__ import annotations

import asyncio

from pydantic import JsonValue
from sqlmodel import col, select

from santro.api.errors import not_found
from santro.api.pagination import next_cursor
from santro.api.schemas import Action, ApiError, Page, Tier, new_id, utcnow
from santro.api.schemas.models import ActionStatus
from santro.bus import EventBus
from santro.bus.events import ToolEventData, ToolFinishedEvent, ToolStartedEvent
from santro.storage import Database
from santro.storage.models import ActionRow

SUMMARY_LIMIT = 280


def clip_summary(text: str | None) -> str | None:
    if text is None:
        return None
    text = " ".join(text.split())
    return text if len(text) <= SUMMARY_LIMIT else text[: SUMMARY_LIMIT - 1] + "…"


class ActionLog:
    def __init__(self, db: Database, bus: EventBus) -> None:
        self._db = db
        self._bus = bus
        # Serialises finishing: the kill switch and a run's own cleanup can race to finish the
        # same action; only the first may change it and emit tool.finished.
        self._finishing = asyncio.Lock()

    async def start(
        self,
        *,
        tool: str,
        args: dict[str, JsonValue],
        tier: Tier,
        run_id: str | None = None,
        session_id: str | None = None,
        untrusted_origin: bool = False,
    ) -> Action:
        row = ActionRow(
            id=new_id("act"),
            run_id=run_id,
            session_id=session_id,
            tool=tool,
            args=dict(args),
            tier=tier,
            untrusted_origin=untrusted_origin,
            status="running",
            started_at=utcnow(),
        )
        async with self._db.session() as s:
            s.add(row)
        action = row.to_contract()
        self._emit(action, started=True)
        return action

    async def finish(
        self,
        action_id: str,
        status: ActionStatus,
        *,
        summary: str | None = None,
        error: ApiError | None = None,
    ) -> Action:
        async with self._finishing:
            return await self._finish_locked(action_id, status, summary=summary, error=error)

    async def _finish_locked(
        self,
        action_id: str,
        status: ActionStatus,
        *,
        summary: str | None = None,
        error: ApiError | None = None,
    ) -> Action:
        async with self._db.session() as s:
            row = await s.get(ActionRow, action_id)
            if row is None:
                raise not_found("Action", action_id)
            if row.status != "running":  # already finished (e.g. by kill): keep first outcome
                return row.to_contract()
            now = utcnow()
            row.status = status
            row.finished_at = now
            row.duration_ms = int((now - row.started_at).total_seconds() * 1000)
            row.result_summary = clip_summary(summary)
            row.error = error.model_dump(mode="json") if error else None
            s.add(row)
            action = row.to_contract()
        # Committed; published before the lock is released (see ``_finishing``).
        self._emit(action, started=False)
        return action

    async def cancel_running(self, *, run_id: str | None = None, reason: str) -> int:
        """Mark running actions (of one run, or all) ``cancelled``. Returns how many.

        The lookup and the updates happen under one lock, so when this returns every action it
        could see has finished *and* its ``tool.finished`` is published, even if the kill
        switch is cancelling the same actions concurrently.
        """
        query = select(ActionRow).where(ActionRow.status == "running")
        if run_id is not None:
            query = query.where(ActionRow.run_id == run_id)
        async with self._finishing:
            async with self._db.session() as s:
                ids = [row.id for row in (await s.exec(query)).all()]
            for action_id in ids:
                await self._finish_locked(
                    action_id, "cancelled", error=ApiError(code="cancelled", message=reason)
                )
        return len(ids)

    async def get(self, action_id: str) -> Action:
        async with self._db.session() as s:
            row = await s.get(ActionRow, action_id)
        if row is None:
            raise not_found("Action", action_id)
        return row.to_contract()

    async def list(
        self,
        *,
        limit: int,
        offset: int,
        session_id: str | None = None,
        run_id: str | None = None,
        tool: str | None = None,
        status: ActionStatus | None = None,
    ) -> Page[Action]:
        query = select(ActionRow)
        if session_id is not None:
            query = query.where(ActionRow.session_id == session_id)
        if run_id is not None:
            query = query.where(ActionRow.run_id == run_id)
        if tool is not None:
            query = query.where(ActionRow.tool == tool)
        if status is not None:
            query = query.where(ActionRow.status == status)
        query = (
            query.order_by(col(ActionRow.started_at).desc(), col(ActionRow.id).desc())
            .offset(offset)
            .limit(limit + 1)
        )
        async with self._db.session() as s:
            rows = list((await s.exec(query)).all())
        return Page[Action](
            items=[r.to_contract() for r in rows[:limit]],
            next_cursor=next_cursor(offset, limit, len(rows)),
        )

    def _emit(self, action: Action, *, started: bool) -> None:
        if action.run_id is None:  # tool events are run-scoped (contract §5)
            return
        data = ToolEventData(run_id=action.run_id, action=action)
        event = (
            ToolStartedEvent(session_id=action.session_id, data=data)
            if started
            else ToolFinishedEvent(session_id=action.session_id, data=data)
        )
        self._bus.publish(event)
