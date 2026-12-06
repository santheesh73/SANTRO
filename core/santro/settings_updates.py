"""Change settings the one way: save ``santro.toml``, then announce ``settings.updated`` so the
voice process, the scheduler and every client follow. Used by ``PATCH /settings`` and by
commands such as "use a female voice"."""

from __future__ import annotations

import asyncio

from santro.api.schemas import Settings, SettingsPatch
from santro.bus import EventBus
from santro.bus.events import SettingsUpdatedData, SettingsUpdatedEvent
from santro.config import SettingsStore


async def apply_settings_patch(
    store: SettingsStore, bus: EventBus, patch: SettingsPatch
) -> Settings:
    settings = await asyncio.to_thread(store.apply_patch, patch)
    bus.publish(SettingsUpdatedEvent(data=SettingsUpdatedData(settings=settings)))
    return settings
