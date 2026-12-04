"""Sessions, messages and run control (contract §4)."""

from __future__ import annotations

from fastapi import APIRouter, Response

from santro.api.deps import ServicesDep
from santro.api.pagination import DEFAULT_LIMIT, LimitQuery, decode_cursor
from santro.api.schemas import (
    Message,
    MessageAccepted,
    MessageCreate,
    Page,
    RunAccepted,
    Session,
    SessionCreate,
    SessionUpdate,
)

router = APIRouter()


@router.post("/sessions", status_code=201, response_model=Session, tags=["sessions"])
async def create_session(services: ServicesDep, body: SessionCreate | None = None) -> Session:
    body = body or SessionCreate()
    return await services.sessions.create(body.title, body.channel)


@router.get("/sessions", response_model=Page[Session], tags=["sessions"])
async def list_sessions(
    services: ServicesDep, limit: LimitQuery = DEFAULT_LIMIT, cursor: str | None = None
) -> Page[Session]:
    return await services.sessions.list(limit, decode_cursor(cursor))


@router.get("/sessions/{session_id}", response_model=Session, tags=["sessions"])
async def get_session(session_id: str, services: ServicesDep) -> Session:
    return await services.sessions.get(session_id)


@router.patch("/sessions/{session_id}", response_model=Session, tags=["sessions"])
async def update_session(session_id: str, body: SessionUpdate, services: ServicesDep) -> Session:
    return await services.sessions.update(session_id, title=body.title)


@router.delete("/sessions/{session_id}", status_code=204, tags=["sessions"])
async def delete_session(session_id: str, services: ServicesDep) -> Response:
    await services.sessions.get(session_id)
    await services.runs.cancel_session(session_id)
    await services.sessions.delete(session_id)
    if services.memory is not None:
        await services.memory.forget_session(session_id)
    return Response(status_code=204)


@router.get("/sessions/{session_id}/messages", response_model=Page[Message], tags=["sessions"])
async def list_messages(
    session_id: str,
    services: ServicesDep,
    limit: LimitQuery = DEFAULT_LIMIT,
    cursor: str | None = None,
) -> Page[Message]:
    return await services.sessions.list_messages(session_id, limit, decode_cursor(cursor))


@router.post(
    "/sessions/{session_id}/messages",
    status_code=202,
    response_model=MessageAccepted,
    tags=["sessions"],
)
async def post_message(
    session_id: str, body: MessageCreate, services: ServicesDep
) -> MessageAccepted:
    message, run_id = await services.runs.submit(
        session_id, body.content, route=body.route_override()
    )
    return MessageAccepted(message=message, run_id=run_id)


@router.post("/runs/{run_id}/cancel", status_code=202, response_model=RunAccepted, tags=["runs"])
async def cancel_run(run_id: str, services: ServicesDep) -> RunAccepted:
    await services.runs.cancel(run_id)
    return RunAccepted(run_id=run_id)
