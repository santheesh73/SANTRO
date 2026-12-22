"""The active mode: switching (atomic, persisted in ``modes.active``), edits, and run snapshots.

``mode.changed`` is published when the active mode changes, and also when the active mode itself
is edited or reset (then ``previous == mode.id``), so the voice process and the app pick up the new
voice and colours.
"""

from __future__ import annotations

import asyncio
import random
from dataclasses import dataclass
from typing import Literal

import structlog

from santro.api.errors import SantroError, not_found
from santro.api.schemas import Channel, Settings, SettingsPatch, VoiceModeInfo
from santro.api.schemas.events import ModeChangedData, ModeChangedEvent, SettingsUpdatedEvent
from santro.api.schemas.requests import ModePatch, ModeSettingsPatch
from santro.bus import EventBus
from santro.config import SettingsStore
from santro.modes.models import VoiceMode
from santro.modes.registry import DEFAULT_MODE, ModeRegistry
from santro.modes.wording import overlay_text
from santro.settings_updates import apply_settings_patch
from voice import voices as catalog
from voice.ipc import BlendWeight, FxConfig, ModeVoice

log = structlog.get_logger(__name__)

Source = Channel | Literal["auto"]


@dataclass(frozen=True, slots=True)
class ModeSnapshot:
    """The mode a run uses from ``run.started`` to the end, whatever happens meanwhile."""

    id: str
    name: str
    overlay: str
    max_spoken_sentences: int


class ModeManager:
    def __init__(self, registry: ModeRegistry, store: SettingsStore, bus: EventBus) -> None:
        self.registry = registry
        self._store = store
        self._bus = bus
        self._lock = asyncio.Lock()
        self._announced = self.active_id

    # -- reads -------------------------------------------------------------------------

    @property
    def settings(self) -> Settings:
        return self._store.settings

    @property
    def active_id(self) -> str:
        wanted = self._store.settings.modes.active
        return wanted if self.registry.get(wanted) is not None else DEFAULT_MODE

    def mode(self, mode_id: str | None = None) -> VoiceMode:
        return self.registry.require(mode_id or self.active_id)

    def info(self, mode_id: str | None = None) -> VoiceModeInfo:
        return self.registry.info(mode_id or self.active_id, self.settings)

    def list(self) -> list[VoiceModeInfo]:
        return [self.registry.info(mode_id, self.settings) for mode_id in self.registry.ids()]

    def snapshot(self, mode_id: str | None = None) -> ModeSnapshot:
        mode = self.mode(mode_id)
        return ModeSnapshot(
            id=mode.id,
            name=mode.name,
            overlay=overlay_text(mode),
            max_spoken_sentences=mode.style.max_spoken_sentences,
        )

    def voice(self, mode_id: str | None = None) -> ModeVoice:
        """The resolved voice for the voice process (``SetMode``/``Configure``)."""
        mode = self.mode(mode_id)
        resolved = self.registry.resolve_voice(mode, self.settings)
        return ModeVoice(
            id=mode.id,
            engine=resolved.engine,
            voice=resolved.voice,
            blend=tuple(BlendWeight(voice=p.voice, weight=p.weight) for p in resolved.blend),
            speed=resolved.speed,
            fx=FxConfig(**mode.fx.model_dump()),
            earcon=mode.earcon and self.settings.modes.earcons,
        )

    def confirmation(self, mode_id: str) -> str:
        """One of the mode's switch lines, at random (``"<Name> mode."`` if it has none)."""
        mode = self.mode(mode_id)
        if not mode.confirmations:
            return f"{mode.name} mode."
        return random.choice(mode.confirmations)  # noqa: S311 - variety, not security

    def lookup(self, mode_id: str) -> VoiceMode:
        mode = self.registry.get(mode_id)
        if mode is None:
            raise not_found("mode", mode_id)
        return mode

    # -- changes -----------------------------------------------------------------------

    async def switch(self, mode_id: str, source: Source = "app") -> VoiceModeInfo:
        """Make ``mode_id`` active. 404 if unknown, 409 if it can't speak on this engine."""
        async with self._lock:
            mode = self.lookup(mode_id)
            if not self.registry.available(mode, self.settings):
                raise SantroError(
                    "conflict",
                    f"{mode.name} mode needs a {' or '.join(mode.engines)} voice; "
                    f"this PC uses {catalog.engine_of(self.settings.models.tts)}.",
                )
            previous = self.active_id
            if previous == mode_id and self._store.settings.modes.active == mode_id:
                return self.info(mode_id)
            self._announced = mode_id  # the settings.updated below is ours: don't re-announce
            await apply_settings_patch(
                self._store, self._bus, SettingsPatch(modes=ModeSettingsPatch(active=mode_id))
            )
            info = self.info(mode_id)
            self._publish(previous, info, source)
            log.info("modes.switched", previous=previous, mode=mode_id, source=source)
            return info

    async def edit(self, mode_id: str, patch: ModePatch) -> VoiceModeInfo:
        async with self._lock:
            self.lookup(mode_id)
            engine = catalog.engine_of(self.settings.models.tts)
            try:
                await asyncio.to_thread(self.registry.save_override, mode_id, patch, engine)
            except ValueError as exc:  # pydantic ValidationError is a ValueError
                raise SantroError("validation_error", str(exc).splitlines()[0][:300]) from exc
            return self._after_edit(mode_id)

    async def reset(self, mode_id: str) -> VoiceModeInfo:
        async with self._lock:
            self.lookup(mode_id)
            if not self.registry.is_builtin(mode_id):
                raise SantroError(
                    "conflict",
                    f"{mode_id} is a custom mode: delete its file in the modes folder instead.",
                )
            await asyncio.to_thread(self.registry.reset, mode_id)
            return self._after_edit(mode_id)

    def _after_edit(self, mode_id: str) -> VoiceModeInfo:
        info = self.info(mode_id)
        if mode_id == self.active_id:
            self._publish(mode_id, info, "app")
        return info

    def _publish(self, previous: str, info: VoiceModeInfo, source: Source) -> None:
        self._bus.publish(
            ModeChangedEvent(data=ModeChangedData(previous=previous, mode=info, source=source))
        )

    def on_settings(self, settings: Settings) -> None:
        """A ``PATCH /settings`` (or the file) changed ``modes.active``: announce it once."""
        del settings
        current = self.active_id
        if current != self._announced:
            previous, self._announced = self._announced, current
            self._publish(previous, self.info(current), "system")

    async def follow(self) -> None:
        """Watch ``settings.updated`` for mode changes made outside :meth:`switch`."""
        subscription = self._bus.subscribe(
            predicate=lambda e: isinstance(e, SettingsUpdatedEvent), name="modes"
        )
        try:
            while True:
                try:
                    await subscription.get()
                except OverflowError:  # the current settings are read anyway
                    subscription.recover()
                self.on_settings(self.settings)
        finally:
            self._bus.unsubscribe(subscription)
