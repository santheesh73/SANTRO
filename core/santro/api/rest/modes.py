"""``/modes`` (contract §4, 1.7.0): list, switch, edit, reset and preview voice modes."""

from __future__ import annotations

from fastapi import APIRouter

from santro.api.deps import ServicesDep
from santro.api.schemas import (
    ModePatch,
    ModePreview,
    ModePreviewAccepted,
    ModeSwitch,
    VoiceModeInfo,
)

router = APIRouter(tags=["modes"])


@router.get("/modes", response_model=list[VoiceModeInfo])
async def list_modes(services: ServicesDep) -> list[VoiceModeInfo]:
    return services.modes.list()


@router.get("/modes/active", response_model=VoiceModeInfo)
async def active_mode(services: ServicesDep) -> VoiceModeInfo:
    return services.modes.info()


@router.put("/modes/active", response_model=VoiceModeInfo)
async def switch_mode(body: ModeSwitch, services: ServicesDep) -> VoiceModeInfo:
    """404 for an unknown mode, 409 if it can't speak with this PC's voice engine."""
    return await services.modes.switch(body.mode, source=body.source or "app")


@router.patch("/modes/{mode_id}", response_model=VoiceModeInfo)
async def edit_mode(mode_id: str, body: ModePatch, services: ServicesDep) -> VoiceModeInfo:
    """Writes ``SANTRO_HOME/modes/<id>.toml``; ``tts.voice`` is for the engine in use."""
    return await services.modes.edit(mode_id, body)


@router.post("/modes/{mode_id}/reset", response_model=VoiceModeInfo)
async def reset_mode(mode_id: str, services: ServicesDep) -> VoiceModeInfo:
    return await services.modes.reset(mode_id)


@router.post("/modes/{mode_id}/preview", status_code=202, response_model=ModePreviewAccepted)
async def preview_mode(
    mode_id: str, services: ServicesDep, body: ModePreview | None = None
) -> ModePreviewAccepted:
    """Speak a sample in that mode without switching (503 when voice isn't running)."""
    mode = services.modes.lookup(mode_id)
    text = (body.text if body and body.text else None) or mode.sample
    await services.voice.preview(services.modes.voice(mode_id), text)
    return ModePreviewAccepted(mode=mode_id, text=text)
