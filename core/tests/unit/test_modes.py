"""Voice modes: registry (presets, overrides, voice resolution), manager (switch, edit, reset),
wording (lines, overlays) and where the overlay sits in the prompt."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from pathlib import Path

import pytest

from santro.api.errors import SantroError
from santro.api.schemas import Settings
from santro.api.schemas.events import (
    ModeChangedEvent,
    SettingsUpdatedData,
    SettingsUpdatedEvent,
)
from santro.api.schemas.requests import ModeFxPatch, ModePatch, ModeTtsPatch
from santro.brain.context import STYLE_GUARD, build_messages
from santro.bus import EventBus
from santro.bus.bus import Subscription
from santro.config import SettingsStore
from santro.config.paths import get_paths
from santro.modes import ModeManager, ModeRegistry
from santro.modes.registry import BUILTIN_IDS
from santro.modes.wording import MAX_OVERLAY_CHARS, line, overlay_text
from santro.proactive.briefs.runner import _greeting

NOW = datetime(2026, 12, 7, 3, 0, tzinfo=UTC)


class InstalledRegistry(ModeRegistry):
    def installed(self, voice: str, engine: str, settings: Settings) -> bool:  # type: ignore[override]
        del voice, engine, settings
        return True


@pytest.fixture
def store(tmp_path: Path) -> SettingsStore:
    store = SettingsStore(get_paths(tmp_path), environ={})
    store.load()
    return store


def kokoro(store: SettingsStore) -> Settings:
    data = store.settings.model_dump()
    data["models"] = {**data["models"], "tts": "kokoro", "tts_voice": "bm_george"}
    return Settings.model_validate(data)


def drain(sub: Subscription) -> list[str]:
    types: list[str] = []
    while sub.pending():
        event = sub._queue.popleft()
        types.append(str(getattr(event, "type", "")))
    return types


# ----------------------------------------------------------------------------- registry


def test_builtins_load_in_order(tmp_path: Path) -> None:
    registry = ModeRegistry(tmp_path / "modes", tmp_path / "voice")
    assert registry.ids()[:4] == list(BUILTIN_IDS)
    for mode_id in BUILTIN_IDS:
        mode = registry.require(mode_id)
        assert mode.name and mode.tagline and mode.sample and mode.confirmations
        assert overlay_text(mode) or mode_id == "normal"
    assert registry.require("nope").id == "normal"


def test_normal_uses_the_settings_voice(tmp_path: Path, store: SettingsStore) -> None:
    registry = InstalledRegistry(tmp_path / "modes", tmp_path / "voice")
    settings = kokoro(store)
    normal = registry.resolve_voice(registry.require("normal"), settings)
    assert (normal.engine, normal.voice, normal.speed) == ("kokoro", "bm_george", 1.0)
    monster = registry.resolve_voice(registry.require("monster"), settings)
    assert monster.voice == "am_onyx+bm_george" and len(monster.blend) == 2
    assert monster.speed < 1.0 and not monster.warnings


def test_missing_voice_falls_back_with_a_warning(tmp_path: Path, store: SettingsStore) -> None:
    registry = ModeRegistry(tmp_path / "modes", tmp_path / "voice")  # nothing downloaded
    work = registry.info("work", store.settings)  # lite profile → piper
    assert work.tts.engine == "piper"
    assert work.tts.voice == store.settings.models.tts_voice
    assert any("isn't downloaded" in w for w in work.warnings)


def test_user_override_and_custom_mode(tmp_path: Path, store: SettingsStore) -> None:
    modes = tmp_path / "modes"
    modes.mkdir()
    (modes / "light.toml").write_text('tagline = "Sunny side up."\n')
    (modes / "pirate.toml").write_text(
        'name = "Pirate"\ntagline = "Arr."\nsample = "Ahoy!"\n'
        '[tts]\nkokoro_voice = "am_fenrir"\n'
        '[ui]\naccent = "#a16207"\n'
        'orb_palette = ["#a16207", "#422006", "#fef3c7"]\nicon = "anchor"\n'
    )
    (modes / "broken.toml").write_text("name = [")
    registry = ModeRegistry(modes, tmp_path / "voice")
    assert registry.ids() == [*BUILTIN_IDS, "pirate"]
    assert registry.is_overridden("light") and not registry.is_overridden("work")
    light = registry.require("light")
    assert light.tagline == "Sunny side up." and light.tts.kokoro_voice == "af_heart"
    assert not registry.is_builtin("pirate")
    assert "broken.toml" in registry.problems


def test_save_override_validates_before_writing(tmp_path: Path, store: SettingsStore) -> None:
    registry = ModeRegistry(tmp_path / "modes", tmp_path / "voice")
    registry.save_override(
        "monster", ModePatch(tts=ModeTtsPatch(voice="am_fenrir", speed=0.85)), "kokoro"
    )
    monster = registry.require("monster")
    assert monster.tts.kokoro_voice == "am_fenrir" and monster.tts.kokoro_blend is None
    assert monster.tts.speed == 0.85 and monster.fx.compressor
    with pytest.raises(ValueError):
        registry.save_override("monster", ModePatch.model_construct(name=""), "kokoro")
    assert registry.require("monster").name == "Monster"
    registry.reset("monster")
    assert not registry.is_overridden("monster")
    assert registry.require("monster").tts.kokoro_blend


# ----------------------------------------------------------------------------- manager


async def test_switch_persists_and_publishes_in_order(tmp_path: Path, store: SettingsStore) -> None:
    bus = EventBus()
    sub = bus.subscribe()
    manager = ModeManager(ModeRegistry(tmp_path / "modes", tmp_path / "voice"), store, bus)
    info = await manager.switch("work", source="voice")
    assert info.id == "work" and manager.active_id == "work"
    assert store.settings.modes.active == "work"
    assert SettingsStore(get_paths(tmp_path), environ={}).load().modes.active == "work"
    assert drain(sub) == ["settings.updated", "mode.changed"]
    await manager.switch("work")
    assert drain(sub) == []  # already active
    with pytest.raises(SantroError) as missing:
        await manager.switch("pirate")
    assert missing.value.code == "not_found"


async def test_switch_to_an_engine_the_mode_cannot_use(
    tmp_path: Path, store: SettingsStore
) -> None:
    modes = tmp_path / "modes"
    modes.mkdir()
    (modes / "kokoro_only.toml").write_text(
        'name = "K"\ntagline = "k"\nsample = "k"\nengines = ["kokoro"]\n'
        '[ui]\naccent = "#000000"\norb_palette = ["#000000", "#111111", "#222222"]\nicon = "k"\n'
    )
    manager = ModeManager(ModeRegistry(modes, tmp_path / "voice"), store, EventBus())
    with pytest.raises(SantroError) as conflict:
        await manager.switch("kokoro_only")  # lite → piper
    assert conflict.value.code == "conflict"


async def test_edit_and_reset_the_active_mode(tmp_path: Path, store: SettingsStore) -> None:
    bus = EventBus()
    manager = ModeManager(ModeRegistry(tmp_path / "modes", tmp_path / "voice"), store, bus)
    await manager.switch("light")
    sub = bus.subscribe(predicate=lambda e: isinstance(e, ModeChangedEvent))
    edited = await manager.edit("light", ModePatch(fx=ModeFxPatch(reverb_mix=0.2)))
    assert edited.fx.reverb_mix == 0.2 and edited.overridden
    event = await sub.get()
    assert isinstance(event, ModeChangedEvent) and event.data.previous == "light"
    reset = await manager.reset("light")
    assert not reset.overridden
    await manager.edit("work", ModePatch(tagline="x"))  # not active: no event
    assert sub.pending() == 1


async def test_settings_patch_announces_once(tmp_path: Path, store: SettingsStore) -> None:
    bus = EventBus()
    manager = ModeManager(ModeRegistry(tmp_path / "modes", tmp_path / "voice"), store, bus)
    sub = bus.subscribe(predicate=lambda e: isinstance(e, ModeChangedEvent))
    data = store.settings.model_dump()
    data["modes"]["active"] = "monster"
    manager._store._settings = Settings.model_validate(data)  # as a PATCH /settings would
    manager.on_settings(manager.settings)
    manager.on_settings(manager.settings)
    event = await sub.get()
    assert isinstance(event, ModeChangedEvent)
    assert (event.data.previous, event.data.mode.id, event.data.source) == (
        "normal",
        "monster",
        "system",
    )
    assert sub.pending() == 0
    assert not isinstance(event, SettingsUpdatedEvent)


async def test_a_mode_change_among_lost_events_is_still_announced(
    tmp_path: Path, store: SettingsStore
) -> None:
    bus = EventBus()
    manager = ModeManager(ModeRegistry(tmp_path / "modes", tmp_path / "voice"), store, bus)
    follower = asyncio.create_task(manager.follow())
    try:
        await asyncio.sleep(0)
        [listener] = bus._subscribers
        listener._maxsize = 1
        sub = bus.subscribe(predicate=lambda e: isinstance(e, ModeChangedEvent))
        for mode in ("monster", "work"):  # the second time round, it must still be listening
            data = store.settings.model_dump()
            data["modes"]["active"] = mode
            store._settings = Settings.model_validate(data)
            for _ in range(3):
                bus.publish(SettingsUpdatedEvent(data=SettingsUpdatedData(settings=store.settings)))
            assert listener.overflowed
            event = await asyncio.wait_for(sub.get(), 5)
            assert isinstance(event, ModeChangedEvent) and event.data.mode.id == mode
            await asyncio.sleep(0.01)
    finally:
        follower.cancel()


def test_voice_and_snapshot(tmp_path: Path, store: SettingsStore) -> None:
    manager = ModeManager(ModeRegistry(tmp_path / "modes", tmp_path / "voice"), store, EventBus())
    voice = manager.voice("monster")
    assert voice.fx.pitch_semitones < 0 and voice.earcon
    assert not manager.voice("normal").fx.pitch_semitones
    snap = manager.snapshot("work")
    assert snap.id == "work" and 0 < len(snap.overlay) <= MAX_OVERLAY_CHARS
    assert manager.confirmation("work") in manager.mode("work").confirmations


# ----------------------------------------------------------------------------- wording


def test_lines_fill_and_fall_back() -> None:
    assert line("monster", "open_app", "Opening Chrome.", app="Chrome") == "Chrome. Unleashed."
    assert line("normal", "open_app", "Opening Chrome.", app="Chrome") == "Opening Chrome."
    assert line("monster", "open_app", "Opening.", wrong="x") == "Opening."  # missing value
    assert line("pirate", "open_app", "Opening.") == "Opening."


def test_brief_greeting_follows_the_mode(store: SettingsStore) -> None:
    data = store.settings.model_dump()
    data["user"]["name"] = "Sam"
    plain = _greeting("morning", Settings.model_validate(data))
    assert plain.startswith("Good morning, Sam.")
    data["modes"]["active"] = "monster"
    assert _greeting("morning", Settings.model_validate(data)).startswith("Rise up, Sam.")
    data["modes"]["active"] = "work"
    assert _greeting("evening", Settings.model_validate(data)).endswith("Summary follows.")


@pytest.mark.parametrize("mode_id", ["monster", "light", "work"])
def test_overlay_sits_between_persona_and_tool_rules(
    tmp_path: Path, store: SettingsStore, mode_id: str
) -> None:
    registry = ModeRegistry(tmp_path / "modes", tmp_path / "voice")
    overlay = overlay_text(registry.require(mode_id))
    built = build_messages(
        settings=store.settings,
        mode="agent",
        user_text="hi",
        history=[],
        profile_facts=[],
        memories=[],
        voice=True,
        style=overlay,
        now=NOW,
    )
    system = built.messages[0]["content"]
    persona_end = system.index(overlay.replace("{user.name}", store.settings.user.name)[:40])
    guard = system.index(STYLE_GUARD)
    tools = system.index("## Tools")
    spoken = system.index("spoken aloud")
    assert 0 < persona_end < guard < tools < spoken
    assert "{user.name}" not in system


def test_overlays_fit_the_lite_budget(tmp_path: Path) -> None:
    registry = ModeRegistry(tmp_path / "modes", tmp_path / "voice")
    for mode_id in BUILTIN_IDS:
        assert len(overlay_text(registry.require(mode_id))) <= MAX_OVERLAY_CHARS
