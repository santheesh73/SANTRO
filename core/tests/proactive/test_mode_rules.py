"""Auto-switch rules: boundaries only, manual overrides hold, wrap past midnight, quiet notify."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from santro.api.schemas import SettingsPatch
from santro.bus import EventBus
from santro.config import SettingsStore
from santro.config.paths import get_paths
from santro.modes import ModeManager, ModeRegistry
from santro.proactive.mode_rules import ModeScheduler, current_window
from santro.proactive.sdk import NotificationDraft


class Router:
    def __init__(self) -> None:
        self.drafts: list[NotificationDraft] = []

    async def deliver(self, draft: NotificationDraft, **_kw: Any) -> None:
        self.drafts.append(draft)


def at(day: int, hour: int, minute: int = 0) -> datetime:
    """UTC == local here; 2026-12-07 is a Monday."""
    return datetime(2026, 12, day, hour, minute, tzinfo=UTC)


@pytest.fixture
def setup(tmp_path: Path) -> tuple[ModeManager, ModeScheduler, Router]:
    store = SettingsStore(get_paths(tmp_path), environ={})
    store.load()
    patch = {"user": {"timezone": "UTC"}, "modes": {"auto_switch": {
        "enabled": True,
        "rules": [
            {"mode": "work", "days": ["mon", "tue", "wed", "thu", "fri"], "start": "09:00",
             "end": "18:00"},
            {"mode": "light", "days": ["sun"], "start": "22:00", "end": "02:00"},
        ],
    }}}  # fmt: skip
    store.apply_patch(SettingsPatch.model_validate(patch))
    manager = ModeManager(ModeRegistry(tmp_path / "modes", tmp_path / "voice"), store, EventBus())
    router = Router()
    return manager, ModeScheduler(manager, router), router  # type: ignore[arg-type]


def test_windows(setup: tuple[ModeManager, ModeScheduler, Router]) -> None:
    settings = setup[0].settings
    assert current_window(settings, at(7, 10))[1] is not None  # Monday 10:00
    assert current_window(settings, at(7, 18))[1] is None  # end is exclusive
    assert current_window(settings, at(12, 10))[1] is None  # Saturday
    wrap, rule = current_window(settings, at(7, 1))  # Monday 01:00, from Sunday 22:00
    assert rule is not None and rule.mode == "light" and wrap == (1, "2026-12-06")


async def test_boundaries_switch_and_manual_holds(
    setup: tuple[ModeManager, ModeScheduler, Router],
) -> None:
    manager, scheduler, router = setup
    assert await scheduler.tick(at(7, 8)) is None  # startup outside rules: no change
    assert await scheduler.tick(at(7, 9)) == "work"
    assert manager.active_id == "work"
    assert router.drafts[-1].priority == "low" and router.drafts[-1].kind == "system"
    await manager.switch("monster", source="app")  # manual override
    assert await scheduler.tick(at(7, 12)) is None
    assert manager.active_id == "monster", "held until the next boundary"
    assert await scheduler.tick(at(7, 18)) == "normal"
    assert await scheduler.tick(at(7, 19)) is None


async def test_startup_inside_a_window_and_disabled(
    setup: tuple[ModeManager, ModeScheduler, Router],
) -> None:
    manager, scheduler, _router = setup
    assert await scheduler.tick(at(6, 23)) == "light"  # Sunday 23:00
    patch = {"modes": {"auto_switch": {"enabled": False}}}
    manager._store.apply_patch(SettingsPatch.model_validate(patch))
    assert await scheduler.tick(at(7, 10)) is None
    assert manager.active_id == "light"
