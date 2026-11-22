"""``GET /health`` — the only unauthenticated endpoint."""

from __future__ import annotations

import time

from fastapi import APIRouter

from santro import __version__
from santro.api.deps import ServicesDep
from santro.api.schemas import CONTRACT_VERSION, Health

router = APIRouter()


@router.get("/health", response_model=Health, tags=["health"])
async def health(services: ServicesDep) -> Health:
    return Health(
        status="ok" if services.brain_ready else "degraded",
        version=__version__,
        contract_version=CONTRACT_VERSION,
        profile=services.settings.profile,
        models_loaded=list(services.models_loaded),
        voice=services.voice.status,
        uptime_s=round(time.monotonic() - services.started, 3),
    )
