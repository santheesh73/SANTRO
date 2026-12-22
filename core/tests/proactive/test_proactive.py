"""P9 acceptance: the proactive engine under frozen time (freezegun).

* The morning brief fires at ``[briefs] morning_time`` in the user's time zone (real
  APScheduler, SQLite job store), runs, and lands as a ``brief`` notification.
* The CI watcher fires on its interval and turns a new failed run into a notification.
* Quiet hours suppress speech (except high priority); speech is rate-limited; routing by
  priority and presence.
"""

from __future__ import annotations

import asyncio
import sys
import types
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import respx
from freezegun import freeze_time
from pydantic import BaseModel, ConfigDict

from santro.api.schemas import Settings, VoiceStatus
from santro.app import CoreOptions, create_app
from santro.brain.fake_llm import FakeLLM
from santro.bus import EventBus
from santro.config.paths import get_paths
from santro.config.secrets import GITHUB_TOKEN, KeyringSecrets
from santro.config.settings import SettingsStore
from santro.proactive.briefs.runner import BriefRunner
from santro.proactive.engine import ProactiveEngine, discover_watchers
from santro.proactive.notifications import NotificationStore
from santro.proactive.notify import NotificationRouter, Presence, in_quiet_hours
from santro.proactive.sdk import BriefContext, BriefSection, NotificationDraft
from santro.services import Services
from santro.storage import open_database
from santro.tools.local import LocalTools
from santro.tools.types import ToolResult

GITHUB = "https://api.github.com"
IST = "Asia/Kolkata"  # UTC+05:30, no DST


def settings_for(tmp_path: Path, **sections: Any) -> Settings:
    base = SettingsStore(get_paths(tmp_path), environ={}).load().model_dump()
    for section, values in sections.items():
        base[section] = {**base[section], **values}
    return Settings.model_validate(base)


class FakeVoice:
    def __init__(self, running: bool = True) -> None:
        self.status = VoiceStatus(running=running, state="idle", available=True, reason=None)
        self.said: list[str] = []

    async def say(self, text: str, *, reply_id: str | None = None) -> bool:
        self.said.append(text)
        return True


@pytest.fixture
def install_sections(monkeypatch: pytest.MonkeyPatch) -> Callable[..., None]:
    """Install brief sections as if Codex had written ``briefs/sections/<name>.py``."""
    package = types.ModuleType("santro.proactive.briefs.sections")
    package.__path__ = []
    monkeypatch.setitem(sys.modules, package.__name__, package)

    def install(name: str, build: Callable[[BriefContext], Any]) -> None:
        module = types.ModuleType(f"{package.__name__}.{name}")
        module.build = build  # type: ignore[attr-defined]
        monkeypatch.setitem(sys.modules, module.__name__, module)

    return install


# ----------------------------------------------------------------------------- routing


@pytest.fixture
async def routing(tmp_path: Path) -> AsyncIterator[Callable[..., Any]]:
    db = await open_database(tmp_path / "s.db")
    store = NotificationStore(db, EventBus())

    def make(settings: Settings, *, voice_running: bool = True, away: bool = False) -> Any:
        voice = FakeVoice(voice_running)
        presence = Presence()
        if not away:
            presence.connected()
        router = NotificationRouter(store, voice, lambda: settings, presence)  # type: ignore[arg-type]
        return router, voice

    yield make
    await db.close()


def draft(priority: str = "normal", key: str = "k1", kind: str = "ci") -> NotificationDraft:
    return NotificationDraft(
        kind=kind,  # type: ignore[arg-type]
        title="Build failed",
        body="ci on main",
        priority=priority,  # type: ignore[arg-type]
        dedupe_key=key,
    )


TELEGRAM = {"enabled": True, "allowed_chat_id": 42}
QUIET = {"enabled": True, "start": "23:00", "end": "07:00"}


async def test_quiet_hours_suppress_speech_except_high(
    routing: Callable[..., Any], tmp_path: Path
) -> None:
    settings = settings_for(tmp_path, user={"timezone": IST}, quiet_hours=QUIET, telegram=TELEGRAM)
    router, voice = routing(settings, away=True)
    with freeze_time("2026-11-25 18:00:00"):  # 23:30 IST: quiet
        assert in_quiet_hours(settings)
        brief = await router.deliver(
            draft(key="b1", kind="brief"), speakable="Morning!", speak=True
        )
        assert brief is not None and brief.delivered_via == ["app"], "no speech, no Telegram"
        urgent = await router.deliver(draft("high", key="h1"), speak=False)
        assert urgent is not None and urgent.delivered_via == ["app", "voice", "telegram"]
    assert voice.said == ["Build failed. ci on main"]
    with freeze_time("2026-11-26 02:30:00"):  # 08:00 IST next morning: not quiet
        assert not in_quiet_hours(settings)
        spoken = await router.deliver(
            draft(key="b2", kind="brief"), speakable="Morning!", speak=True
        )
        assert spoken is not None and "voice" in spoken.delivered_via
    assert voice.said[-1] == "Morning!"


async def test_spoken_rate_limit(routing: Callable[..., Any], tmp_path: Path) -> None:
    settings = settings_for(tmp_path, quiet_hours={"enabled": False})
    router, voice = routing(settings)
    with freeze_time("2026-11-25 09:00:00") as frozen:
        first = await router.deliver(draft(key="a", kind="brief"), speak=True)
        frozen.tick(timedelta(minutes=5))
        second = await router.deliver(draft(key="b", kind="brief"), speak=True)
        high = await router.deliver(draft("high", key="c"))
        frozen.tick(timedelta(minutes=11))
        third = await router.deliver(draft(key="d", kind="brief"), speak=True)
    assert [n.delivered_via for n in (first, second, high, third)] == [  # type: ignore[union-attr]
        ["app", "voice"],
        ["app"],  # 5 min after the last speech: rate-limited
        ["app", "voice"],  # high priority is never rate-limited (and resets the clock)
        ["app", "voice"],  # 11 min after the high one
    ]
    assert len(voice.said) == 3


async def test_priority_presence_and_dedupe(routing: Callable[..., Any], tmp_path: Path) -> None:
    settings = settings_for(tmp_path, quiet_hours={"enabled": False}, telegram=TELEGRAM)
    present, voice = routing(settings, away=False)
    away, _ = routing(settings, away=True)
    silent, _ = routing(settings, voice_running=False)
    low = await present.deliver(draft("low", key="l"))
    normal_here = await present.deliver(draft("normal", key="n1"))
    normal_away = await away.deliver(draft("normal", key="n2"))
    high_no_voice = await silent.deliver(draft("high", key="h"))
    assert low.delivered_via == ["app"]  # type: ignore[union-attr]
    assert normal_here.delivered_via == ["app"], "not spoken, not sent while you're here"  # type: ignore[union-attr]
    assert normal_away.delivered_via == ["app", "telegram"]  # type: ignore[union-attr]
    assert high_no_voice.delivered_via == ["app", "telegram"]  # type: ignore[union-attr]
    assert await present.deliver(draft("high", key="n1")) is None, "dedupe_key seen"
    assert voice.said == []


# ----------------------------------------------------------------------------- briefs


async def test_brief_runner_composes_sections_in_order(
    routing: Callable[..., Any], tmp_path: Path, install_sections: Callable[..., None]
) -> None:
    async def weather(ctx: BriefContext) -> BriefSection:
        assert ctx.kind == "morning" and ctx.now.tzinfo is not None
        return BriefSection(
            name="weather", title="Weather", lines=["31°C, sunny"], speakable="Sunny, 31 degrees."
        )

    async def calendar(ctx: BriefContext) -> BriefSection:
        return BriefSection(
            name="calendar", title="Today", lines=["10:00 standup"], speakable="Standup at ten."
        )

    async def broken(ctx: BriefContext) -> BriefSection:
        raise RuntimeError("feed down")

    async def empty(ctx: BriefContext) -> None:
        return None

    for name, build in (
        ("weather", weather),
        ("calendar", calendar),
        ("jobs", broken),
        ("todos", empty),
    ):
        install_sections(name, build)
    settings = settings_for(
        tmp_path,
        user={"name": "Santheesh"},
        briefs={"sections": ["calendar", "weather", "jobs", "missing", "todos"]},
    )
    router, _voice = routing(settings)
    runner = BriefRunner(
        lambda: settings,
        lambda name, kind: BriefContext(
            settings=settings, http=None, log=None, state=None, _call_tool=None, kind=kind
        ),
        router,
    )  # type: ignore[arg-type]
    brief = await runner.compose("morning")
    assert [s.name for s in brief.sections] == ["calendar", "weather"]
    assert brief.skipped == ["jobs", "missing"]
    assert brief.text.index("Today") < brief.text.index("Weather")
    assert brief.speakable.startswith("Good morning, Santheesh.")
    assert brief.speakable.endswith("Standup at ten. Sunny, 31 degrees.")

    nothing = BriefRunner(
        lambda: settings_for(tmp_path, briefs={"sections": []}), lambda *a: None, router
    )  # type: ignore[arg-type,return-value]
    assert (await nothing.compose("evening")).text.endswith("Nothing new to report.")


# ----------------------------------------------------------------------------- engine


@asynccontextmanager
async def running_core(tmp_path: Path, **options: Any) -> AsyncIterator[Services]:
    """The core's lifespan in this test's event loop (so frozen time and the scheduler agree)."""
    app = create_app(
        CoreOptions(
            home=tmp_path, fake_llm=FakeLLM(), ingest=False, configure_logs=False, **options
        )
    )
    async with app.router.lifespan_context(app):
        yield app.state.services


async def wait_for(predicate: Callable[[], Any], timeout: float = 10.0) -> Any:
    deadline = asyncio.get_running_loop().time() + timeout
    while True:
        value = await predicate()
        if value:
            return value
        if asyncio.get_running_loop().time() > deadline:
            raise AssertionError("timed out")
        await asyncio.sleep(0.05)


def write_settings(tmp_path: Path, text: str) -> None:
    (tmp_path / "santro.toml").write_text(text, encoding="utf-8")


async def test_morning_brief_fires_on_schedule(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, install_sections: Callable[..., None]
) -> None:
    monkeypatch.setenv("SANTRO_PROACTIVE", "1")

    async def headline(ctx: BriefContext) -> BriefSection:
        return BriefSection(
            name="news", title="News", lines=[f"It is {ctx.now:%H:%M}"], speakable="Quiet news day."
        )

    install_sections("news", headline)
    write_settings(
        tmp_path,
        f'[user]\ntimezone = "{IST}"\n'
        '[briefs]\nmorning_time = "07:30"\nevening_enabled = false\nsections = ["news"]\n',
    )
    with freeze_time("2026-11-25 01:59:50", real_asyncio=True) as frozen:  # 07:29:50 IST
        async with running_core(tmp_path) as services:
            scheduler = services.proactive.scheduler
            assert scheduler is not None
            due = scheduler.next_run("brief:morning")
            assert due.astimezone(UTC) == datetime(2026, 11, 25, 2, 0, tzinfo=UTC)
            assert scheduler.next_run("brief:evening") is None, "disabled briefs aren't scheduled"

            async def briefs() -> list[Any]:
                return (await services.notifications.list(limit=10, offset=0)).items

            assert await briefs() == []
            frozen.move_to("2026-11-25 02:00:01")  # 07:30:01 IST
            scheduler.wakeup()
            (notification,) = await wait_for(briefs)
            assert notification.kind == "brief" and notification.title == "Morning brief"
            assert "It is 07:30" in notification.body and "News" in notification.body
            assert notification.delivered_via == ["app"], "voice isn't running"
            nxt = scheduler.next_run("brief:morning").astimezone(UTC)
            assert nxt == datetime(2026, 11, 26, 2, 0, tzinfo=UTC), "tomorrow, same time"
            session = await services.sessions.find_or_create("Briefs", "system")
            messages = (await services.sessions.list_messages(session.id, 10, 0)).items
            assert any(m.role == "assistant" and "Good morning" in m.content for m in messages)


async def test_ci_watcher_fires_on_its_interval(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SANTRO_PROACTIVE", "1")
    KeyringSecrets().set(GITHUB_TOKEN, "ghp_test")
    write_settings(
        tmp_path,
        "[briefs]\nmorning_enabled = false\nevening_enabled = false\n"
        '[watchers.github_ci]\nenabled = true\nrepos = ["me/santro"]\ninterval_s = 300\n',
    )

    def run(run_id: int, conclusion: str, branch: str = "main") -> dict[str, Any]:
        return {
            "id": run_id,
            "name": "ci",
            "status": "completed",
            "conclusion": conclusion,
            "head_branch": branch,
            # pragma: allowlist nextline secret
            "head_sha": "abcdef1234567",
            "event": "push",
            "created_at": "2026-11-25T09:00:00Z",
            "html_url": f"https://github.com/me/santro/actions/runs/{run_id}",
        }

    with (
        respx.mock(assert_all_called=False) as api,
        freeze_time("2026-11-25 09:00:00", real_asyncio=True) as frozen,
    ):
        route = api.get(f"{GITHUB}/repos/me/santro/actions/runs").respond(
            json={"workflow_runs": [run(1, "success")]}
        )
        async with running_core(tmp_path) as services:
            scheduler = services.proactive.scheduler
            assert scheduler is not None
            assert scheduler.next_run("watcher:github_ci").astimezone(UTC) == datetime(
                2026, 11, 25, 9, 5, tzinfo=UTC
            )

            frozen.move_to("2026-11-25 09:05:01")
            scheduler.wakeup()
            await wait_for(lambda: _called(route, 1))
            # Let the first run *finish* before the next interval: with max_instances=1 a run
            # still in progress makes the scheduler skip the next one (Windows CI was slow
            # enough to hit this).
            await wait_for(lambda: _finished(scheduler, "watcher:github_ci", 1))
            assert (await services.notifications.list(limit=10, offset=0)).items == [], "baseline"

            route.respond(
                json={
                    "workflow_runs": [
                        run(3, "failure"),
                        run(2, "failure", "feature-x"),
                        run(1, "success"),
                    ]
                }
            )
            frozen.move_to("2026-11-25 09:10:02")
            scheduler.wakeup()

            async def notes() -> list[Any]:
                return (await services.notifications.list(limit=10, offset=0)).items

            found = await wait_for(lambda: _at_least(notes, 2))
    by_link = {n.link.rsplit("/", 1)[-1]: n for n in found}
    assert by_link["3"].priority == "high" and by_link["3"].kind == "ci"
    assert by_link["2"].priority == "normal", "feature branches are normal priority"
    assert by_link["3"].title == "CI failed: me/santro" and "main" in by_link["3"].body


async def _finished(scheduler: Any, job_id: str, times: int) -> bool:
    return bool(scheduler.finished.get(job_id, 0) >= times)


async def _called(route: Any, times: int) -> bool:
    return bool(route.call_count >= times)


async def _at_least(fetch: Callable[[], Any], n: int) -> Any:
    items = await fetch()
    return items if len(items) >= n else None


async def test_settings_change_reschedules(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SANTRO_PROACTIVE", "1")
    from santro.api.schemas import SettingsPatch
    from santro.bus.events import SettingsUpdatedData, SettingsUpdatedEvent

    with freeze_time("2026-11-25 00:00:00", real_asyncio=True):
        async with running_core(tmp_path) as services:
            scheduler = services.proactive.scheduler
            assert scheduler is not None and scheduler.next_run("watcher:calendar") is None
            updated = services.settings_store.apply_patch(
                SettingsPatch.model_validate(
                    {
                        "briefs": {"morning_time": "06:15"},
                        "watchers": {"calendar": {"enabled": True}},
                    }
                )
            )
            services.bus.publish(SettingsUpdatedEvent(data=SettingsUpdatedData(settings=updated)))

            async def moved() -> bool:
                run = scheduler.next_run("brief:morning")
                return run is not None and run.astimezone(UTC).hour == 6 and run.minute == 15

            await wait_for(moved)
            assert scheduler.next_run("watcher:calendar") is not None

            # More changes than its queue holds: it ends up on the last one all the same.
            [listener] = [s for s in services.bus._subscribers if s.name == "proactive"]
            listener._maxsize = 1
            updated = services.settings_store.apply_patch(
                SettingsPatch.model_validate({"watchers": {"calendar": {"enabled": False}}})
            )
            for _ in range(3):
                services.bus.publish(
                    SettingsUpdatedEvent(data=SettingsUpdatedData(settings=updated))
                )
            assert listener.overflowed

            async def off() -> bool:
                return scheduler.next_run("watcher:calendar") is None

            await wait_for(off)
            assert not listener.overflowed


def test_builtin_watchers_are_discovered() -> None:
    watchers = discover_watchers()
    assert {"github_ci", "email_vip", "calendar"} <= set(watchers)
    assert watchers["calendar"].default_interval_s == 60


class NoteArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = ""


async def test_plugins_may_only_call_read_tools(tmp_path: Path) -> None:
    tools = LocalTools()

    async def lookup(args: BaseModel) -> ToolResult:
        return ToolResult(content='{"items": [1, 2]}')

    async def save(args: BaseModel) -> ToolResult:
        raise AssertionError("must never run")

    tools.register(
        "notes.lookup", description="Find notes.", tier="read", model=NoteArgs, fn=lookup
    )
    tools.register("notes.save", description="Save.", tier="write", model=NoteArgs, fn=save)
    async with running_core(tmp_path, tools=tools) as services:
        engine: ProactiveEngine = services.proactive
        ctx = engine._context("test")
        assert await ctx.call_tool("notes.lookup") == {"items": [1, 2]}
        with pytest.raises(PermissionError, match="read tools"):
            await ctx.call_tool("notes.save", text="x")
        await ctx.state.set("cursor", {"page": 2})
        assert await engine._context("test").state.get("cursor") == {"page": 2}
        assert await engine._context("other").state.get("cursor") is None, "state is per plug-in"


async def test_brief_endpoint_runs_without_sections(tmp_path: Path) -> None:
    async with running_core(tmp_path) as services:
        run_id = await services.proactive.run_brief("evening")
        assert run_id.startswith("run_")

        async def stored() -> list[Any]:
            return (await services.notifications.list(limit=5, offset=0)).items

        (notification,) = await wait_for(stored)
        assert (
            notification.title == "Evening brief" and "Nothing new to report" in notification.body
        )
