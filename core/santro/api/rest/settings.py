"""``/settings`` and ``/tools`` (contract §4)."""

from __future__ import annotations

from fastapi import APIRouter

from santro.api.deps import ServicesDep
from santro.api.schemas import Settings, SettingsPatch, Tool, ToolUpdate
from santro.settings_updates import apply_settings_patch

router = APIRouter()


@router.get("/settings", response_model=Settings, tags=["settings"])
async def get_settings(services: ServicesDep) -> Settings:
    return services.settings


@router.patch("/settings", response_model=Settings, tags=["settings"])
async def patch_settings(body: SettingsPatch, services: ServicesDep) -> Settings:
    return await apply_settings_patch(services.settings_store, services.bus, body)


@router.get("/tools", response_model=list[Tool], tags=["tools"])
async def list_tools(services: ServicesDep) -> list[Tool]:
    return services.tools.list()


@router.patch("/tools/{name}", response_model=Tool, tags=["tools"])
async def patch_tool(name: str, body: ToolUpdate, services: ServicesDep) -> Tool:
    return await services.tools.set_enabled(name, body.enabled)
