"""``/voice/*`` (contract §4)."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Query

from santro.api.deps import ServicesDep
from santro.api.schemas import VoiceDevices, VoiceOption, VoiceStatus
from santro.voice_bridge.voices import voice_options

router = APIRouter()


@router.post("/voice/start", response_model=VoiceStatus, tags=["voice"])
async def voice_start(services: ServicesDep) -> VoiceStatus:
    return await services.voice.start()


@router.post("/voice/stop", response_model=VoiceStatus, tags=["voice"])
async def voice_stop(services: ServicesDep) -> VoiceStatus:
    return await services.voice.stop()


@router.post("/voice/mute", response_model=VoiceStatus, tags=["voice"])
async def voice_mute(services: ServicesDep) -> VoiceStatus:
    return await services.voice.mute()


@router.post("/voice/unmute", response_model=VoiceStatus, tags=["voice"])
async def voice_unmute(services: ServicesDep) -> VoiceStatus:
    return await services.voice.unmute()


@router.post("/voice/ptt/start", response_model=VoiceStatus, tags=["voice"])
async def ptt_start(services: ServicesDep) -> VoiceStatus:
    return await services.voice.ptt_start()


@router.post("/voice/ptt/stop", response_model=VoiceStatus, tags=["voice"])
async def ptt_stop(services: ServicesDep) -> VoiceStatus:
    return await services.voice.ptt_stop()


@router.get("/voice/devices", response_model=VoiceDevices, tags=["voice"])
async def voice_devices(services: ServicesDep) -> VoiceDevices:
    return await services.voice.devices()


@router.get("/voice/voices", response_model=list[VoiceOption], tags=["voice"])
async def voice_voices(
    services: ServicesDep,
    engine: Literal["kokoro", "piper"] | None = Query(
        default=None, description="Default: the engine in models.tts (1.7.0)"
    ),
) -> list[VoiceOption]:
    """The voices for an engine; works without the voice extra."""
    return voice_options(services.settings, services.paths, engine=engine)
