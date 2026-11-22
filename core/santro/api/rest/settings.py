"""``/settings`` and ``/tools`` (contract §4)."""

from __future__ import annotations

import asyncio

from fastapi import APIRouter

from santro.api.deps import ServicesDep
from santro.api.schemas import Settings, SettingsPatch, Tool, ToolUpdate
from santro.bus.events import SettingsUpdatedData, SettingsUpdatedEvent

router = APIRouter()


@router.get("/settings", response_model=Settings, tags=["settings"])
async def get_settings(services: ServicesDep) -> Settings:
    return services.settings


@router.patch("/settings", response_model=Settings, tags=["settings"])
async def patch_settings(body: SettingsPatch, services: ServicesDep) -> Settings:
    settings = await asyncio.to_thread(services.settings_store.apply_patch, body)
    services.bus.publish(SettingsUpdatedEvent(data=SettingsUpdatedData(settings=settings)))
    return settings


@router.get("/tools", response_model=list[Tool], tags=["tools"])
async def list_tools(services: ServicesDep) -> list[Tool]:
    return services.tools.list()


@router.patch("/tools/{name}", response_model=Tool, tags=["tools"])
async def patch_tool(name: str, body: ToolUpdate, services: ServicesDep) -> Tool:
    return await services.tools.set_enabled(name, body.enabled)
