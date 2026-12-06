"""REST routers (contract §4)."""

from __future__ import annotations

from fastapi import APIRouter, Depends

from santro.api.auth import require_token
from santro.api.errors import ERROR_RESPONSES
from santro.api.rest import (
    approvals,
    control,
    health,
    memory,
    modes,
    notifications,
    sessions,
    settings,
    voice,
)
from santro.api.schemas import API_PREFIX


def build_router() -> APIRouter:
    root = APIRouter(prefix=API_PREFIX, responses=ERROR_RESPONSES)
    root.include_router(health.router)
    authed = APIRouter(dependencies=[Depends(require_token)])
    for module in (sessions, approvals, memory, notifications, settings, voice, modes, control):
        authed.include_router(module.router)
    root.include_router(authed)
    return root
