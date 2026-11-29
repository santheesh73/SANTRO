"""Approvals and the action audit log (contract §4)."""

from __future__ import annotations

from fastapi import APIRouter

from santro.api.deps import ServicesDep
from santro.api.pagination import DEFAULT_LIMIT, LimitQuery, decode_cursor
from santro.api.schemas import Action, Approval, ApprovalDecision, Page
from santro.api.schemas.models import ActionStatus, ApprovalStatus

router = APIRouter()


@router.get("/approvals", response_model=Page[Approval], tags=["approvals"])
async def list_approvals(
    services: ServicesDep,
    status: ApprovalStatus | None = None,
    limit: LimitQuery = DEFAULT_LIMIT,
    cursor: str | None = None,
) -> Page[Approval]:
    return await services.approvals.list(limit=limit, offset=decode_cursor(cursor), status=status)


@router.post("/approvals/{approval_id}", response_model=Approval, tags=["approvals"])
async def decide_approval(
    approval_id: str, body: ApprovalDecision, services: ServicesDep
) -> Approval:
    # Voice resolves approvals in-process; REST callers (app, Telegram bot, CLI) name themselves.
    return await services.approvals.decide(
        approval_id,
        approve=body.decision == "approve",
        channel=body.channel or "app",
        note=body.note,
    )


@router.get("/actions", response_model=Page[Action], tags=["actions"])
async def list_actions(
    services: ServicesDep,
    session_id: str | None = None,
    run_id: str | None = None,
    tool: str | None = None,
    status: ActionStatus | None = None,
    limit: LimitQuery = DEFAULT_LIMIT,
    cursor: str | None = None,
) -> Page[Action]:
    return await services.actions.list(
        limit=limit,
        offset=decode_cursor(cursor),
        session_id=session_id,
        run_id=run_id,
        tool=tool,
        status=status,
    )
