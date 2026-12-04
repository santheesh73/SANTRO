"""Approvals for ``write`` / ``dangerous`` actions (contract ``Approval``).

Rules enforced here, whatever the caller:

* ``dangerous`` approvals can only be **approved** from the app channel (voice, Telegram and the
  CLI may deny them).
* An approval is decided exactly once; later decisions get ``conflict`` (409).
* Pending approvals expire after their TTL (default 5 min), when their run ends, on ``/kill``
  and on core restart.
"""

from __future__ import annotations

import asyncio
from datetime import timedelta

import structlog
from pydantic import JsonValue
from sqlmodel import col, func, select

from santro.api.errors import SantroError, not_found
from santro.api.pagination import next_cursor
from santro.api.schemas import Action, Approval, Channel, Page, new_id, utcnow
from santro.api.schemas.models import ApprovalStatus, ApprovalTier
from santro.bus import EventBus
from santro.bus.events import ApprovalEventData, ApprovalRequestedEvent, ApprovalResolvedEvent
from santro.storage import Database
from santro.storage.models import ApprovalRow

DEFAULT_TTL_S = 300.0
APP_ONLY_TIERS: frozenset[str] = frozenset({"dangerous"})

log = structlog.get_logger(__name__)


def can_approve(tier: str, channel: Channel, *, untrusted_origin: bool = False) -> bool:
    """Contract §3: dangerous → app only; write → app, voice, Telegram or the CLI.

    Anything of untrusted origin is app-only too: after Santro has read attacker-controlled
    text, a spoken or chat "yes" is too easy to social-engineer.
    """
    if tier in APP_ONLY_TIERS or untrusted_origin:
        return channel == "app"
    return channel in ("app", "voice", "telegram", "cli")


class ApprovalService:
    def __init__(self, db: Database, bus: EventBus, *, ttl_s: float = DEFAULT_TTL_S) -> None:
        self._db = db
        self._bus = bus
        self.ttl_s = ttl_s
        self._waiters: dict[str, asyncio.Future[Approval]] = {}
        self._lock = asyncio.Lock()

    async def request(
        self,
        *,
        action: Action,
        tier: ApprovalTier,
        reason: str,
        preview: str | None = None,
        untrusted_origin: bool = False,
        ttl_s: float | None = None,
    ) -> Approval:
        if action.run_id is None or action.session_id is None:
            raise ValueError("approvals belong to a run")
        now = utcnow()
        args: dict[str, JsonValue] = dict(action.args)
        row = ApprovalRow(
            id=new_id("apr"),
            run_id=action.run_id,
            session_id=action.session_id,
            action_id=action.id,
            tool=action.tool,
            args=args,
            tier=tier,
            untrusted_origin=untrusted_origin or action.untrusted_origin,
            reason=reason,
            preview=preview,
            voice_allowed=tier not in APP_ONLY_TIERS
            and not (untrusted_origin or action.untrusted_origin),
            status="pending",
            created_at=now,
            expires_at=now + timedelta(seconds=self.ttl_s if ttl_s is None else ttl_s),
        )
        self._waiters[row.id] = asyncio.get_running_loop().create_future()
        async with self._db.session() as s:
            s.add(row)
        approval = row.to_contract()
        self._bus.publish(
            ApprovalRequestedEvent(
                session_id=approval.session_id, data=ApprovalEventData(approval=approval)
            )
        )
        return approval

    async def wait(self, approval: Approval) -> Approval:
        """Block until decided or expired (expiry is applied here when the TTL passes)."""
        waiter = self._waiters.get(approval.id)
        if waiter is None:
            return await self.get(approval.id)
        timeout = max(0.0, (approval.expires_at - utcnow()).total_seconds())
        try:
            return await asyncio.wait_for(asyncio.shield(waiter), timeout)
        except TimeoutError:
            return await self._resolve(approval.id, "expired", None, None, strict=False)
        finally:
            if waiter.done():
                self._waiters.pop(approval.id, None)

    async def decide(
        self, approval_id: str, *, approve: bool, channel: Channel, note: str | None = None
    ) -> Approval:
        current = await self.get(approval_id)
        if current.status != "pending":
            raise SantroError("conflict", f"Approval is already {current.status}")
        if approve and not can_approve(
            current.tier, channel, untrusted_origin=current.untrusted_origin
        ):
            what = (
                "Actions based on external content"
                if current.untrusted_origin
                else (f"{current.tier} actions")
            )
            raise SantroError(
                "permission",
                f"{what} can only be approved in the Santro app",
                details={"tier": current.tier, "channel": channel},
            )
        status: ApprovalStatus = "approved" if approve else "denied"
        return await self._resolve(approval_id, status, channel, note, strict=True)

    async def expire_for_run(self, run_id: str) -> int:
        return await self._expire_where(ApprovalRow.run_id == run_id)

    async def expire_all(self) -> int:
        return await self._expire_where(None)

    async def _expire_where(self, clause: object | None) -> int:
        query = select(ApprovalRow.id).where(ApprovalRow.status == "pending")
        if clause is not None:
            query = query.where(clause)  # type: ignore[arg-type]
        async with self._db.session() as s:
            ids = list((await s.exec(query)).all())
        for approval_id in ids:
            await self._resolve(approval_id, "expired", None, None, strict=False)
        return len(ids)

    async def _resolve(
        self,
        approval_id: str,
        status: ApprovalStatus,
        channel: Channel | None,
        note: str | None,
        *,
        strict: bool,
    ) -> Approval:
        async with self._lock, self._db.session() as s:
            row = await s.get(ApprovalRow, approval_id)
            if row is None:
                raise not_found("Approval", approval_id)
            if row.status != "pending":
                if strict:
                    raise SantroError("conflict", f"Approval is already {row.status}")
                return row.to_contract()
            row.status = status
            row.resolved_by = channel
            row.note = note
            s.add(row)
            approval = row.to_contract()
        self._bus.publish(
            ApprovalResolvedEvent(
                session_id=approval.session_id, data=ApprovalEventData(approval=approval)
            )
        )
        waiter = self._waiters.get(approval_id)
        if waiter is not None and not waiter.done():
            waiter.set_result(approval)
        log.info("approval.resolved", approval_id=approval_id, status=status, by=channel)
        return approval

    async def get(self, approval_id: str) -> Approval:
        async with self._db.session() as s:
            row = await s.get(ApprovalRow, approval_id)
        if row is None:
            raise not_found("Approval", approval_id)
        return row.to_contract()

    async def list(
        self, *, limit: int, offset: int, status: ApprovalStatus | None = None
    ) -> Page[Approval]:
        query = select(ApprovalRow)
        if status is not None:
            query = query.where(ApprovalRow.status == status)
        query = (
            query.order_by(col(ApprovalRow.created_at).desc(), col(ApprovalRow.id).desc())
            .offset(offset)
            .limit(limit + 1)
        )
        async with self._db.session() as s:
            rows = list((await s.exec(query)).all())
        return Page[Approval](
            items=[r.to_contract() for r in rows[:limit]],
            next_cursor=next_cursor(offset, limit, len(rows)),
        )

    async def pending_count(self) -> int:
        query = select(func.count()).select_from(ApprovalRow).where(ApprovalRow.status == "pending")
        async with self._db.session() as s:
            return int((await s.exec(query)).one())
