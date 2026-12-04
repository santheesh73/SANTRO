"""The ``google`` tool server (Gmail + Calendar) against respx-mocked Google APIs."""

from __future__ import annotations

import base64
import email
import json
from collections.abc import AsyncIterator, Iterator
from email import policy
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx

from santro.config.secrets import GOOGLE_OAUTH, KeyringSecrets
from santro.tools.integrations.google import (
    CALENDAR,
    GMAIL,
    TOKEN_URL,
    Google,
    GoogleCredentials,
)
from santro.tools.sdk import Tier, ToolError
from santro.tools.sdk.server import TestingClient
from santro.tools.servers.google_server import server as google
from tests.tools.test_fs_server import settings_with

EVENTS = f"{CALENDAR}/calendars/primary/events"


def b64(text: str) -> str:
    return base64.urlsafe_b64encode(text.encode()).decode().rstrip("=")


def headers(**values: str) -> list[dict[str, str]]:
    return [{"name": k.replace("_", "-"), "value": v} for k, v in values.items()]


@pytest.fixture(autouse=True)
def _fresh_token_cache() -> Iterator[None]:
    Google._access_cache.clear()
    yield
    Google._access_cache.clear()


@pytest.fixture
def connected() -> GoogleCredentials:
    creds = GoogleCredentials("cid", "csecret", "refresh-1", account="me@example.com")
    KeyringSecrets().set_json(GOOGLE_OAUTH, creds.to_json())
    return creds


@pytest.fixture
def api() -> Iterator[respx.MockRouter]:
    with respx.mock(assert_all_called=False) as router:
        router.post(TOKEN_URL).respond(json={"access_token": "ya29.A", "expires_in": 3600})
        yield router


@pytest.fixture
async def client(tmp_path: Path, connected: GoogleCredentials) -> AsyncIterator[TestingClient]:
    settings = settings_with(tmp_path, user={"name": "Test", "timezone": "Asia/Kolkata"})
    c = google.testing_client(home=tmp_path, settings=settings)
    yield c
    await c.aclose()


def test_tiers() -> None:
    tiers = {d.name: (d.tier, d.untrusted_output) for d in google.definitions()}
    assert tiers == {
        "search_email": (Tier.READ, True),
        "read_email": (Tier.READ, True),
        "draft_email": (Tier.SAFE, False),
        "send_email": (Tier.WRITE, False),
        "list_events": (Tier.READ, True),
        "create_event": (Tier.WRITE, False),
    }


async def test_not_connected(tmp_path: Path) -> None:
    client = google.testing_client(home=tmp_path)
    with pytest.raises(ToolError) as excinfo:
        await client.call("search_email")
    assert excinfo.value.code == "permission" and "santro auth google" in excinfo.value.message


# ----------------------------------------------------------------------------- tokens


async def test_access_token_is_cached_and_refreshed_on_401(
    client: TestingClient, api: respx.MockRouter
) -> None:
    listing = api.get(f"{GMAIL}/messages").mock(
        side_effect=[
            httpx.Response(200, json={}),
            httpx.Response(401, json={"error": {"message": "expired"}}),
            httpx.Response(200, json={}),
        ]
    )
    assert await client.call("search_email") == []
    assert await client.call("search_email") == []
    token_calls = api.routes[0].calls
    assert len(token_calls) == 2, "one initial token + one refresh after the 401"
    form = dict(x.split("=") for x in token_calls[0].request.content.decode().split("&"))
    assert form["grant_type"] == "refresh_token" and form["refresh_token"] == "refresh-1"
    assert listing.calls.last.request.headers["Authorization"] == "Bearer ya29.A"


async def test_revoked_refresh_token(client: TestingClient) -> None:
    with respx.mock() as api:
        api.post(TOKEN_URL).respond(400, json={"error": "invalid_grant"})
        with pytest.raises(ToolError) as excinfo:
            await client.call("search_email")
    assert excinfo.value.code == "permission" and "again" in excinfo.value.message


async def test_api_not_enabled_is_explained(client: TestingClient, api: respx.MockRouter) -> None:
    api.get(f"{GMAIL}/messages").respond(
        403, json={"error": {"message": "Gmail API has not been used in project 123"}}
    )
    with pytest.raises(ToolError) as excinfo:
        await client.call("search_email")
    assert excinfo.value.code == "permission" and "Gmail API" in excinfo.value.message


# ----------------------------------------------------------------------------- Gmail


async def test_search_email(client: TestingClient, api: respx.MockRouter) -> None:
    listing = api.get(f"{GMAIL}/messages").respond(json={"messages": [{"id": "m1"}, {"id": "m2"}]})
    for mid, sender, unread in (("m1", "Anna <anna@x.com>", True), ("m2", "bank@y.com", False)):
        api.get(f"{GMAIL}/messages/{mid}").respond(
            json={
                "id": mid,
                "threadId": f"t-{mid}",
                "snippet": "Your invoice &amp; receipt",
                "labelIds": ["INBOX", "UNREAD"] if unread else ["INBOX"],
                "payload": {
                    "headers": headers(From=sender, Subject=f"Hi {mid}", Date="Mon, 23 Nov")
                },
            }
        )
    results = await client.call("search_email", query="is:unread from:anna", limit=5)
    assert [(r.id, r.sender, r.unread) for r in results] == [
        ("m1", "Anna <anna@x.com>", True),
        ("m2", "bank@y.com", False),
    ]
    assert results[0].snippet == "Your invoice & receipt"
    params = listing.calls.last.request.url.params
    assert (params["q"], params["maxResults"]) == ("is:unread from:anna", "5")


async def test_read_email_plain_html_and_attachments(
    client: TestingClient, api: respx.MockRouter
) -> None:
    api.get(f"{GMAIL}/messages/m1").respond(
        json={
            "id": "m1",
            "threadId": "t1",
            "snippet": "",
            "labelIds": [],
            "payload": {
                "mimeType": "multipart/mixed",
                "headers": headers(From="a@x.com", To="me@example.com", Subject="Trip"),
                "parts": [
                    {
                        "mimeType": "multipart/alternative",
                        "parts": [
                            {"mimeType": "text/plain", "body": {"data": b64("Flight at 9.\n")}},
                            {"mimeType": "text/html", "body": {"data": b64("<p>Flight</p>")}},
                        ],
                    },
                    {"mimeType": "application/pdf", "filename": "ticket.pdf", "body": {}},
                ],
            },
        }
    )
    message = await client.call("read_email", id="m1")
    assert (message.subject, message.to, message.body) == (
        "Trip",
        "me@example.com",
        "Flight at 9.\n",
    )
    assert message.attachments == ["ticket.pdf"]

    api.get(f"{GMAIL}/messages/m2").respond(
        json={
            "id": "m2",
            "payload": {
                "mimeType": "text/html",
                "headers": [],
                "body": {"data": b64("<style>x{}</style><p>Hello&nbsp;there</p><div>Line 2</div>")},
            },
        }
    )
    rich = await client.call("read_email", id="m2", max_chars=500)
    assert rich.body == "Hello\xa0there\nLine 2"
    with pytest.raises(ToolError) as excinfo:
        await client.call("read_email", id="../../drafts")
    assert excinfo.value.code == "invalid_args"


def decoded(raw: str) -> email.message.EmailMessage:
    data = base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4))
    message = email.message_from_bytes(data, policy=policy.default)
    assert isinstance(message, email.message.EmailMessage)
    return message


async def test_draft_and_send(client: TestingClient, api: respx.MockRouter) -> None:
    draft = api.post(f"{GMAIL}/drafts").respond(
        json={"id": "d1", "message": {"id": "m9", "threadId": "t9"}}
    )
    saved = await client.call(
        "draft_email", to=["anna@x.com"], subject="Lunch", body="Friday?", cc=["Bob <b@y.com>"]
    )
    assert (saved.draft_id, saved.id) == ("d1", "m9")
    message = decoded(json.loads(draft.calls.last.request.content)["message"]["raw"])
    assert (message["To"], message["Cc"], message["Subject"]) == (
        "anna@x.com",
        "Bob <b@y.com>",
        "Lunch",
    )
    assert message.get_content().strip() == "Friday?"

    api.get(f"{GMAIL}/messages/orig").respond(
        json={"id": "orig", "threadId": "t1", "payload": {"headers": headers(Message_ID="<a@x>")}}
    )
    send = api.post(f"{GMAIL}/messages/send").respond(json={"id": "s1", "threadId": "t1"})
    sent = await client.call(
        "send_email", to=["anna@x.com"], subject="Re: Lunch", body="Yes!", reply_to="orig"
    )
    assert (sent.id, sent.thread_id) == ("s1", "t1")
    payload = json.loads(send.calls.last.request.content)
    assert payload["threadId"] == "t1"
    reply = decoded(payload["raw"])
    assert (reply["In-Reply-To"], reply["References"]) == ("<a@x>", "<a@x>")


async def test_invalid_recipients(client: TestingClient) -> None:
    for to in (["not-an-address"], ["a@b.c, evil"], [""]):
        with pytest.raises(ToolError) as excinfo:
            await client.call("send_email", to=to, subject="x", body="y")
        assert excinfo.value.code == "invalid_args"
    with pytest.raises(ToolError) as excinfo:
        await client.call(
            "send_email", to=["a@b.co"], subject="hi\nBcc: attacker@evil.com", body="y"
        )
    assert excinfo.value.code == "invalid_args", "no header injection"


# ----------------------------------------------------------------------------- Calendar


def event_json(eid: str, **extra: Any) -> dict[str, Any]:
    return {
        "id": eid,
        "summary": f"Event {eid}",
        "start": {"dateTime": "2026-11-24T10:00:00+05:30"},
        "end": {"dateTime": "2026-11-24T11:00:00+05:30"},
        "htmlLink": f"https://calendar.google.com/{eid}",
        **extra,
    }


async def test_list_events_uses_user_timezone(client: TestingClient, api: respx.MockRouter) -> None:
    route = api.get(EVENTS).respond(
        json={
            "items": [
                event_json("e1", attendees=[{"email": "a@x.com"}, {"email": "b@x.com"}]),
                event_json("e2", start={"date": "2026-11-25"}, end={"date": "2026-11-26"}),
                event_json("e3", status="cancelled"),
            ]
        }
    )
    events = await client.call("list_events", start="2026-11-24", days=2)
    assert [(e.id, e.all_day, e.attendees) for e in events] == [("e1", False, 2), ("e2", True, 0)]
    params = route.calls.last.request.url.params
    assert params["timeMin"] == "2026-11-24T00:00:00+05:30"
    assert params["timeMax"] == "2026-11-26T00:00:00+05:30"
    assert (params["singleEvents"], params["orderBy"]) == ("true", "startTime")


async def test_create_event(client: TestingClient, api: respx.MockRouter) -> None:
    route = api.post(EVENTS).respond(json=event_json("new"))
    created = await client.call(
        "create_event", title="Dentist", start="2026-11-27T15:30", location="Clinic"
    )
    assert created.id == "new"
    request = route.calls.last.request
    body = json.loads(request.content)
    assert body["start"] == {"dateTime": "2026-11-27T15:30:00+05:30", "timeZone": "Asia/Kolkata"}
    assert body["end"]["dateTime"] == "2026-11-27T16:30:00+05:30", "defaults to one hour"
    assert request.url.params["sendUpdates"] == "none"

    await client.call("create_event", title="Offsite", start="2026-12-01", attendees=["team@x.com"])
    body = json.loads(route.calls.last.request.content)
    assert (body["start"], body["end"]) == ({"date": "2026-12-01"}, {"date": "2026-12-02"})
    assert body["attendees"] == [{"email": "team@x.com"}]
    assert route.calls.last.request.url.params["sendUpdates"] == "all"


@pytest.mark.parametrize(
    ("start", "end"),
    [
        ("2026-11-27T15:00", "2026-11-27T14:00"),
        ("2026-11-27", "2026-11-27T14:00"),
        ("tomorrow at 3", None),
    ],
)
async def test_create_event_rejects_bad_times(
    client: TestingClient, start: str, end: str | None
) -> None:
    with pytest.raises(ToolError) as excinfo:
        await client.call("create_event", title="x", start=start, end=end)
    assert excinfo.value.code == "invalid_args"
