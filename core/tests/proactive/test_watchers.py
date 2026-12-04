"""Built-in watchers against mocked APIs: baselines, new items, priorities, errors."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx
import pytest
import respx
import structlog
from freezegun import freeze_time

from santro.config.secrets import GITHUB_TOKEN, GOOGLE_OAUTH, KeyringSecrets
from santro.proactive.sdk import WatcherContext
from santro.proactive.watchers.calendar import CalendarWatcher
from santro.proactive.watchers.email_vip import EmailVipWatcher, vip_query
from santro.proactive.watchers.github_ci import GithubCiWatcher
from santro.tools.integrations.google import CALENDAR, GMAIL, TOKEN_URL, Google
from tests.proactive.test_proactive import settings_for


class MemoryState:
    def __init__(self) -> None:
        self.data: dict[str, Any] = {}

    async def get(self, key: str, default: Any = None) -> Any:
        return self.data.get(key, default)

    async def set(self, key: str, value: Any) -> None:
        self.data[key] = value


async def no_tools(name: str, **args: Any) -> Any:
    raise AssertionError("not used")


def context(
    tmp_path: Path, http: httpx.AsyncClient, state: MemoryState, **settings: Any
) -> WatcherContext:
    return WatcherContext(
        settings=settings_for(tmp_path, **settings),
        http=http,
        log=structlog.get_logger("test"),
        state=state,
        _call_tool=no_tools,
    )


@pytest.fixture(autouse=True)
def _google_tokens() -> None:
    Google._access_cache.clear()


def connect_google() -> None:
    KeyringSecrets().set_json(
        GOOGLE_OAUTH, {"client_id": "c", "client_secret": "s", "refresh_token": "r"}
    )


async def test_github_watcher_without_a_token_explains_once(tmp_path: Path) -> None:
    state = MemoryState()
    async with httpx.AsyncClient() as http:
        ctx = context(
            tmp_path,
            http,
            state,
            watchers={"github_ci": {"enabled": True, "repos": ["me/x"], "interval_s": 300}},
        )
        assert await GithubCiWatcher().check(ctx) == []
        assert "santro auth github" in state.data["last_error"]
        assert await GithubCiWatcher().check(ctx) == []


async def test_github_watcher_ignores_successes_and_running(tmp_path: Path) -> None:
    KeyringSecrets().set(GITHUB_TOKEN, "ghp")
    state = MemoryState()

    def run(i: int, status: str, conclusion: str | None) -> dict[str, Any]:
        return {
            "id": i,
            "name": "ci",
            "status": status,
            "conclusion": conclusion,
            "head_branch": "main",
            "head_sha": "abc1234",
            "event": "push",
            "created_at": "",
            "html_url": "",
        }

    with respx.mock() as api:
        route = api.get("https://api.github.com/repos/me/x/actions/runs")
        route.respond(json={"workflow_runs": [run(1, "completed", "success")]})
        async with httpx.AsyncClient() as http:
            ctx = context(
                tmp_path,
                http,
                state,
                watchers={"github_ci": {"enabled": True, "repos": ["me/x"], "interval_s": 300}},
            )
            assert await GithubCiWatcher().check(ctx) == []  # baseline
            route.respond(
                json={
                    "workflow_runs": [
                        run(3, "in_progress", None),
                        run(2, "completed", "success"),
                        run(1, "completed", "success"),
                    ]
                }
            )
            assert await GithubCiWatcher().check(ctx) == []
            route.respond(
                json={
                    "workflow_runs": [
                        run(3, "completed", "timed_out"),
                        run(2, "completed", "success"),
                    ]
                }
            )
            (draft,) = await GithubCiWatcher().check(ctx)
    assert draft.dedupe_key == "ci:me/x:3" and draft.priority == "high"


async def test_email_vip_watcher(tmp_path: Path) -> None:
    connect_google()
    state = MemoryState()
    settings = {
        "watchers": {
            "email_vip": {
                "enabled": True,
                "senders": ["boss@x.com", "mom@y.com"],
                "interval_s": 300,
            }
        }
    }
    assert vip_query(["a@b.c", "d@e.f"]) == "is:unread newer_than:2d (from:a@b.c OR from:d@e.f)"

    def message(mid: str) -> dict[str, Any]:
        return {
            "id": mid,
            "threadId": f"t{mid}",
            "snippet": "x" * 300,
            "labelIds": ["UNREAD"],
            "payload": {
                "headers": [
                    {"name": "From", "value": '"The Boss" <boss@x.com>'},
                    {"name": "Subject", "value": f"Re: plan {mid}"},
                ]
            },
        }

    with respx.mock() as api:
        api.post(TOKEN_URL).respond(json={"access_token": "a", "expires_in": 3600})
        listing = api.get(f"{GMAIL}/messages").respond(json={"messages": [{"id": "m1"}]})
        api.get(f"{GMAIL}/messages/m1").respond(json=message("m1"))
        api.get(f"{GMAIL}/messages/m2").respond(json=message("m2"))
        async with httpx.AsyncClient() as http:
            ctx = context(tmp_path, http, state, **settings)
            assert await EmailVipWatcher().check(ctx) == []  # baseline
            listing.respond(json={"messages": [{"id": "m2"}, {"id": "m1"}]})
            (draft,) = await EmailVipWatcher().check(ctx)
            assert await EmailVipWatcher().check(ctx) == [], "already told"
    assert listing.calls.last.request.url.params["q"].endswith(
        "(from:boss@x.com OR from:mom@y.com)"
    )
    assert draft.title == "Email from The Boss" and draft.priority == "high"
    assert draft.body.startswith("Re: plan m2\n") and len(draft.body) < 200, (
        "subject + short snippet only"
    )
    assert draft.link == "https://mail.google.com/mail/u/0/#inbox/tm2"


async def test_calendar_watcher_lead_time(tmp_path: Path) -> None:
    connect_google()
    settings = {
        "user": {"timezone": "Asia/Kolkata"},
        "watchers": {"calendar": {"enabled": True, "lead_minutes": 10}},
    }

    def event(eid: str, start: str, **extra: Any) -> dict[str, Any]:
        return {
            "id": eid,
            "summary": f"Meeting {eid}",
            "start": {"dateTime": start},
            "end": {"dateTime": start},
            "location": "Room 4",
            **extra,
        }

    with respx.mock() as api, freeze_time("2026-11-25 04:22:00"):  # 09:52 IST
        api.post(TOKEN_URL).respond(json={"access_token": "a", "expires_in": 3600})
        route = api.get(f"{CALENDAR}/calendars/primary/events").respond(
            json={
                "items": [
                    event("e1", "2026-11-25T10:00:00+05:30"),
                    {
                        "id": "e2",
                        "summary": "Holiday",
                        "start": {"date": "2026-11-25"},
                        "end": {"date": "2026-11-26"},
                    },
                ]
            }
        )
        async with httpx.AsyncClient() as http:
            ctx = context(tmp_path, http, MemoryState(), **settings)
            (draft,) = await CalendarWatcher().check(ctx)
    assert draft.title == "Meeting e1 in 8 min" and draft.body == "Starts 10:00 at Room 4."
    assert draft.dedupe_key == "calendar:e1:2026-11-25T10:00:00+05:30"
    params = route.calls.last.request.url.params
    assert (
        params["timeMin"] == "2026-11-25T09:51:00+05:30"
        and params["timeMax"] == "2026-11-25T10:02:00+05:30"
    )
