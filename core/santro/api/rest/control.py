"""``/briefs/{kind}/run`` and the ``/kill`` switch (contract §4)."""

from __future__ import annotations

import asyncio
from typing import Literal

import structlog
from fastapi import APIRouter

from santro.api.deps import ServicesDep
from santro.api.schemas import KillResult, RunAccepted

BRIEFS_SESSION_TITLE = "Briefs"

router = APIRouter()
log = structlog.get_logger(__name__)


@router.post("/briefs/{kind}/run", status_code=202, response_model=RunAccepted, tags=["briefs"])
async def run_brief(kind: Literal["morning", "evening"], services: ServicesDep) -> RunAccepted:
    session = await services.sessions.find_or_create(BRIEFS_SESSION_TITLE, "system")
    _, run_id = await services.runs.submit(
        session.id,
        f"Run the {kind} brief",
        role="system",
        channel="system",
        route="agent",
        brain=services.brief_brain,
    )
    return RunAccepted(run_id=run_id)


@router.post("/kill", response_model=KillResult, tags=["control"])
async def kill(services: ServicesDep) -> KillResult:
    """Stop everything: runs, running actions, pending approvals, speech. Budget: < 500 ms."""
    voice_task = asyncio.create_task(services.voice.stop_activity())
    expire_task = asyncio.create_task(services.approvals.expire_all())
    cancelled_runs, cancelled_actions = await services.runs.kill()
    voice_stopped, _ = await asyncio.gather(voice_task, expire_task)
    log.warning("kill_switch", runs=cancelled_runs, actions=cancelled_actions)
    return KillResult(
        cancelled_runs=cancelled_runs,
        cancelled_actions=cancelled_actions,
        voice_stopped=voice_stopped,
    )
