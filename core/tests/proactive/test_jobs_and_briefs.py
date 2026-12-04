"""C9: the jobs watcher and the brief sections, offline (respx for feeds and Open-Meteo, fake
tool calls). The last test renders a full sample morning brief (see sample_morning_brief.md)."""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import httpx
import pytest
import respx
import structlog

from santro.proactive.briefs.runner import BriefRunner
from santro.proactive.briefs.sections import (
    calendar,
    email,
    focus,
    github,
    greeting,
    jobs,
    todos,
    weather,
)
from santro.proactive.sdk import BriefContext, BriefKind
from santro.proactive.watchers.jobs import JobsWatcher, matching, parse_feed
from tests.proactive.test_proactive import settings_for
from tests.proactive.test_watchers import MemoryState, context

IST = ZoneInfo("Asia/Kolkata")
NOW = datetime(2026, 12, 1, 7, 30, tzinfo=IST)
SAMPLE = Path(__file__).with_name("sample_morning_brief.md")

RSS = """<?xml version="1.0"?><rss version="2.0"><channel><title>Jobs</title>
<item><title>Senior AI Engineer (GenAI)</title><link>https://jobs.example/1</link>
  <description>Build LLM agents. Location: Remote (India).</description></item>
<item><title>Full Stack Developer</title><link>https://jobs.example/2</link>
  <description>React + FastAPI. Coimbatore, Tamil Nadu.</description></item>
<item><title>ML Engineer</title><link>https://jobs.example/3</link>
  <description>On-site in Berlin only.</description></item>
<item><title>Sales Manager</title><link>https://jobs.example/4</link>
  <description>Remote.</description></item>
</channel></rss>"""

JSON_FEED = {
    "version": "https://jsonfeed.org/version/1.1",
    "items": [
        {
            "url": "https://board.example/a",
            "title": "GenAI intern",
            "content_text": "Work from home, 6 months.",
            "tags": ["python"],
        },
        {"url": "https://board.example/b", "title": "Accountant", "content_text": "India"},
    ],
}

JOB_SETTINGS = {
    "enabled": True,
    "feeds": ["https://jobs.example/rss", "https://board.example/feed.json"],
    "keywords": ["AI engineer", "ML engineer", "full stack", "GenAI", "intern"],
    "locations": ["Remote", "India", "Coimbatore", "Tamil Nadu"],
}


def mock_feeds() -> None:
    respx.get("https://jobs.example/rss").mock(
        return_value=httpx.Response(200, text=RSS, headers={"content-type": "application/rss+xml"})
    )
    respx.get("https://board.example/feed.json").mock(
        return_value=httpx.Response(200, json=JSON_FEED)
    )


# ----------------------------------------------------------------------------- jobs watcher


def test_parse_and_match() -> None:
    parsed = parse_feed(RSS.encode())
    assert [j.url for j in parsed] == [f"https://jobs.example/{i}" for i in range(1, 5)]
    assert parse_feed(json.dumps(JSON_FEED).encode(), "application/feed+json")[0].title == (
        "GenAI intern"
    )
    found = matching(parsed, JOB_SETTINGS["keywords"], JOB_SETTINGS["locations"])
    assert [j.title for j in found] == ["Senior AI Engineer (GenAI)", "Full Stack Developer"]
    assert len(matching(parsed, [], [])) == 4, "no keywords and no locations: everything"
    assert parse_feed(b"not a feed") == []


@respx.mock
async def test_jobs_watcher_reports_each_match_once(tmp_path: Path) -> None:
    mock_feeds()
    state = MemoryState()
    async with httpx.AsyncClient() as http:
        ctx = context(tmp_path, http, state, watchers={"jobs": JOB_SETTINGS})
        drafts = await JobsWatcher().check(ctx)
        assert [(d.title, d.priority) for d in drafts] == [
            ("Job: Senior AI Engineer (GenAI)", "high"),  # two keywords in the title
            ("Job: Full Stack Developer", "normal"),
            ("Job: GenAI intern", "high"),
        ]
        assert all(d.kind == "job" and d.dedupe_key.startswith("job:") for d in drafts)
        assert drafts[0].link == "https://jobs.example/1"
        assert await JobsWatcher().check(ctx) == [], "already reported"


@respx.mock
async def test_jobs_watcher_survives_a_broken_feed(tmp_path: Path) -> None:
    respx.get("https://jobs.example/rss").mock(return_value=httpx.Response(503))
    respx.get("https://board.example/feed.json").mock(side_effect=httpx.ConnectTimeout("slow"))
    async with httpx.AsyncClient() as http:
        ctx = context(tmp_path, http, MemoryState(), watchers={"jobs": JOB_SETTINGS})
        assert await JobsWatcher().check(ctx) == []
        empty = context(tmp_path, http, MemoryState(), watchers={"jobs": {"enabled": True}})
        assert await JobsWatcher().check(empty) == []


@respx.mock
async def test_first_check_of_a_big_feed_is_capped(tmp_path: Path) -> None:
    items = "".join(
        f"<item><title>AI engineer {i}</title><link>https://big.example/{i}</link>"
        "<description>Remote</description></item>"
        for i in range(30)
    )
    respx.get("https://big.example/rss").mock(
        return_value=httpx.Response(200, text=f"<rss><channel>{items}</channel></rss>")
    )
    settings = {**JOB_SETTINGS, "feeds": ["https://big.example/rss"]}
    async with httpx.AsyncClient() as http:
        ctx = context(tmp_path, http, MemoryState(), watchers={"jobs": settings})
        assert len(await JobsWatcher().check(ctx)) == 5


# ----------------------------------------------------------------------------- sections

ToolMap = dict[str, Any]


def tools(results: ToolMap) -> Callable[..., Any]:
    async def call(name: str, **args: Any) -> Any:
        if name not in results:
            raise LookupError(f"{name} is not installed")
        value = results[name]
        return value(**args) if callable(value) else value

    return call


def brief_context(
    tmp_path: Path,
    http: httpx.AsyncClient,
    results: ToolMap,
    *,
    kind: BriefKind = "morning",
    state: MemoryState | None = None,
    **settings: Any,
) -> BriefContext:
    settings.setdefault("user", {"name": "Santheesh", "timezone": "Asia/Kolkata"})
    return BriefContext(
        settings=settings_for(tmp_path, **settings),
        http=http,
        log=structlog.get_logger("test"),
        state=state or MemoryState(),
        _call_tool=tools(results),
        now=NOW,
        kind=kind,
    )


EVENTS = [
    {
        "title": "Standup",
        "start": "2026-12-01T10:00:00+05:30",
        "end": "2026-12-01T10:15:00+05:30",
        "all_day": False,
        "location": None,
    },
    {
        "title": "Design review",
        "start": "2026-12-01T15:00:00+05:30",
        "end": "2026-12-01T16:00:00+05:30",
        "all_day": False,
        "location": "Room 2",
    },
]
TODOS = [
    {"id": "a", "text": "Buy milk", "done": False, "due": None},
    {"id": "b", "text": "Submit assignment", "done": False, "due": "2026-12-01"},
    {"id": "c", "text": "Old task", "done": True, "due": None},
    {"id": "d", "text": "Pay rent", "done": False, "due": "2026-11-30"},
]
EMAILS = [
    {"sender": "Anna Rao <anna@work.example>", "subject": "Q4 plan", "unread": True},
    {"sender": "newsletter@shop.example", "subject": "Sale!", "unread": True},
]
RUNS = [{"workflow": "ci", "status": "completed", "conclusion": "failure", "branch": "main"}]
PULLS = [{"number": 7, "title": "Add jobs watcher"}]
FORECAST = {
    "current": {"temperature_2m": 24.6, "weather_code": 1},
    "daily": {
        "weather_code": [61, 0],
        "temperature_2m_max": [31.4, 30.0],
        "temperature_2m_min": [22.1, 21.0],
        "precipitation_probability_max": [70, 5],
    },
}
ALL_TOOLS: ToolMap = {
    "google.list_events": EVENTS,
    "google.search_email": EMAILS,
    "github.ci_status": RUNS,
    "github.pulls": PULLS,
    "notes.todo_list": TODOS,
}


async def test_sections_skip_when_their_source_is_missing(tmp_path: Path) -> None:
    async with httpx.AsyncClient() as http:
        ctx = brief_context(tmp_path, http, {})
        for module in (weather, calendar, email, github, todos, jobs, focus):
            assert await module.build(ctx) is None, module.__name__
        assert (await greeting.build(ctx)).title == "Good morning, Santheesh."


@respx.mock
async def test_weather_uses_open_meteo_and_geocodes_the_city_once(tmp_path: Path) -> None:
    geocode = respx.get(weather.GEOCODE).mock(
        return_value=httpx.Response(200, json={"results": [{"latitude": 11.0, "longitude": 76.96}]})
    )
    forecast = respx.get(weather.FORECAST).mock(return_value=httpx.Response(200, json=FORECAST))
    state = MemoryState()
    async with httpx.AsyncClient() as http:
        user = {"name": "Santheesh", "timezone": "Asia/Kolkata", "city": "Coimbatore"}
        section = await weather.build(brief_context(tmp_path, http, {}, state=state, user=user))
        assert section is not None
        assert section.lines == [
            "Now 25 °C in Coimbatore",
            "Light rain, 22–31 °C",
            "70% chance of rain",
        ]
        assert section.speakable == "Light rain today, up to 31 degrees. Take an umbrella."
        evening = await weather.build(
            brief_context(tmp_path, http, {}, state=state, kind="evening", user=user)
        )
        assert evening is not None and evening.lines[0] == "Clear sky, 21–30 °C"
    assert geocode.call_count == 1, "the city's coordinates are remembered"
    assert forecast.calls.last.request.url.params["timezone"] == "Asia/Kolkata"


@respx.mock
async def test_weather_unavailable_is_skipped(tmp_path: Path) -> None:
    respx.get(weather.FORECAST).mock(return_value=httpx.Response(500))
    async with httpx.AsyncClient() as http:
        user = {"name": "S", "timezone": "Asia/Kolkata", "latitude": 11.0, "longitude": 77.0}
        assert await weather.build(brief_context(tmp_path, http, {}, user=user)) is None


async def test_calendar_todos_email_github_focus(tmp_path: Path) -> None:
    async with httpx.AsyncClient() as http:
        ctx = brief_context(
            tmp_path,
            http,
            ALL_TOOLS,
            watchers={
                "github_ci": {"repos": ["santheesh73/SANTRO"]},
                "email_vip": {"senders": ["anna@work.example"]},
            },
        )
        cal = await calendar.build(ctx)
        assert cal is not None and cal.lines == ["10:00 Standup", "15:00 Design review (Room 2)"]
        assert cal.speakable == "You have 2 events today. First is Standup at 10:00."
        todo = await todos.build(ctx)
        assert todo is not None
        assert todo.lines == ["Pay rent (overdue)", "Submit assignment (due)", "Buy milk"]
        mail = await email.build(ctx)
        assert mail is not None and mail.lines[0] == "★ Anna Rao: Q4 plan"
        gh = await github.build(ctx)
        assert gh is not None and gh.speakable == "CI is failing on SANTRO. 1 pull request open."
        suggestion = await focus.build(ctx)
        assert suggestion is not None
        assert suggestion.lines == ["Do “Pay rent” in your free block, 10:15–15:00."]
    for section in (cal, todo, mail, gh, suggestion):
        assert section.speakable.count(".") <= 3, section.name


async def test_empty_sources_still_say_so(tmp_path: Path) -> None:
    async with httpx.AsyncClient() as http:
        ctx = brief_context(
            tmp_path, http, {"google.list_events": [], "notes.todo_list": []}, kind="evening"
        )
        cal = await calendar.build(ctx)
        assert cal is not None and cal.speakable == "Your calendar is free tomorrow."
        assert (await todos.build(ctx)).lines == ["No open todos."]  # type: ignore[union-attr]
        assert await focus.build(ctx) is None


@respx.mock
async def test_sample_morning_brief(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    mock_feeds()
    respx.get(weather.FORECAST).mock(return_value=httpx.Response(200, json=FORECAST))
    async with httpx.AsyncClient() as http:
        settings = {
            "user": {
                "name": "Santheesh",
                "timezone": "Asia/Kolkata",
                "city": "Coimbatore",
                "latitude": 11.0,
                "longitude": 76.96,
            },
            "briefs": {
                "sections": [
                    "greeting",
                    "weather",
                    "calendar",
                    "email",
                    "github",
                    "jobs",
                    "todos",
                    "focus",
                ]
            },
            "watchers": {
                "jobs": JOB_SETTINGS,
                "github_ci": {"repos": ["santheesh73/SANTRO"]},
                "email_vip": {"senders": ["anna@work.example"]},
            },
        }
        states: dict[str, MemoryState] = {}

        def ctx_for(name: str, kind: BriefKind) -> BriefContext:
            state = states.setdefault(name, MemoryState())
            return brief_context(tmp_path, http, ALL_TOOLS, kind=kind, state=state, **settings)

        resolved = ctx_for("greeting", "morning").settings
        runner = BriefRunner(lambda: resolved, ctx_for, router=None)  # type: ignore[arg-type]
        brief = await runner.compose("morning")
    rendered = f"{brief.text}\n\n---\nSpoken: {brief.speakable}\n"
    with capsys.disabled():
        # The console may not be UTF-8 (Windows CI uses cp1252): replace what it can't show.
        encoding = getattr(sys.stdout, "encoding", None) or "utf-8"
        shown = rendered.encode(encoding, errors="replace").decode(encoding)
        print("\n" + shown)  # noqa: T201 - C9 asks for the sample brief in the test output
    assert brief.skipped == []
    assert [s.name for s in brief.sections] == [
        "weather", "calendar", "email", "github", "jobs", "todos", "focus",
    ]  # fmt: skip
    assert brief.speakable.startswith("Good morning, Santheesh. It's Tuesday, 1 December.")
    if os.environ.get("SANTRO_UPDATE_SNAPSHOTS") == "1" or not SAMPLE.exists():
        SAMPLE.write_text(rendered, encoding="utf-8")
    assert rendered == SAMPLE.read_text(encoding="utf-8")
