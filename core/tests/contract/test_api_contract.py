"""Contract §1–§5 black-box tests. Run against every server in ``conftest.TARGETS``.

These assert only what the contract promises, so the real core (P1) must pass them unchanged.
"""

from __future__ import annotations

import asyncio
import re
from typing import Any

import httpx
import pytest
import websockets

from santro.api.schemas import (
    CONTRACT_VERSION,
    Action,
    Approval,
    Fact,
    Health,
    KillResult,
    Message,
    MessageAccepted,
    Notification,
    Page,
    RunAccepted,
    Session,
    Settings,
    Tool,
    VoiceDevices,
    VoiceModeInfo,
    VoiceOption,
    VoiceStatus,
)
from tests.contract.harness import ContractClient, LiveServer, assert_run_ordering

TS = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z$")

# Every authenticated endpoint in §4, with a body where one is required.
AUTHED: list[tuple[str, str, dict[str, Any] | None]] = [
    ("POST", "/sessions", {}),
    ("GET", "/sessions", None),
    ("GET", "/sessions/ses_x", None),
    ("PATCH", "/sessions/ses_x", {"title": "x"}),
    ("DELETE", "/sessions/ses_x", None),
    ("GET", "/sessions/ses_x/messages", None),
    ("POST", "/sessions/ses_x/messages", {"content": "hi"}),
    ("POST", "/runs/run_x/cancel", None),
    ("GET", "/approvals", None),
    ("POST", "/approvals/apr_x", {"decision": "approve"}),
    ("GET", "/actions", None),
    ("GET", "/memory/facts", None),
    ("POST", "/memory/facts", {"kind": "semantic", "content": "x"}),
    ("PATCH", "/memory/facts/fct_x", {"content": "x"}),
    ("DELETE", "/memory/facts/fct_x", None),
    ("GET", "/notifications", None),
    ("POST", "/notifications/ntf_x/read", None),
    ("GET", "/settings", None),
    ("PATCH", "/settings", {}),
    ("GET", "/tools", None),
    ("PATCH", "/tools/notes.list", {"enabled": True}),
    ("POST", "/voice/start", None),
    ("POST", "/voice/stop", None),
    ("POST", "/voice/mute", None),
    ("POST", "/voice/unmute", None),
    ("POST", "/voice/ptt/start", None),
    ("POST", "/voice/ptt/stop", None),
    ("GET", "/voice/devices", None),
    ("GET", "/voice/voices", None),
    ("GET", "/modes", None),
    ("GET", "/modes/active", None),
    ("PUT", "/modes/active", {"mode": "work"}),
    ("PATCH", "/modes/work", {"tagline": "x"}),
    ("POST", "/modes/work/reset", None),
    ("POST", "/modes/work/preview", {}),
    ("POST", "/briefs/morning/run", None),
    ("POST", "/kill", None),
]


def assert_error(response: httpx.Response, status: int, code: str) -> dict[str, Any]:
    assert response.status_code == status, response.text
    body = response.json()
    assert set(body) == {"error"}, body
    assert body["error"]["code"] == code, body
    assert isinstance(body["error"]["message"], str) and body["error"]["message"]
    assert response.headers["x-santro-contract"] == CONTRACT_VERSION
    return dict(body["error"])


# ----------------------------------------------------------------------------- §1 transport & auth


async def test_health_is_public_and_versioned(live: LiveServer) -> None:
    async with httpx.AsyncClient(base_url=live.base_url) as http:
        response = await http.get("/health")
    assert response.status_code == 200
    assert response.headers["x-santro-contract"] == CONTRACT_VERSION
    assert response.headers["content-type"].startswith("application/json")
    health = Health.model_validate(response.json())
    assert health.contract_version == CONTRACT_VERSION
    assert health.uptime_s >= 0


SECURITY_HEADERS = {
    "x-content-type-options": "nosniff",
    "cache-control": "no-store",
    "x-frame-options": "DENY",
    "referrer-policy": "no-referrer",
}


async def test_security_headers_on_every_response(live: LiveServer) -> None:
    async with httpx.AsyncClient(base_url=live.base_url) as http:
        responses = [await http.get("/health"), await http.get("/sessions")]  # 200 and 401
    for response in responses:
        for name, value in SECURITY_HEADERS.items():
            assert response.headers.get(name) == value, (response.url, name)


@pytest.mark.parametrize("host", ["localhost", "127.0.0.1", "[::1]"])
async def test_loopback_host_names_are_accepted(live: LiveServer, host: str) -> None:
    async with httpx.AsyncClient(base_url=live.base_url) as http:
        response = await http.get("/health", headers={"Host": f"{host}:{live.port}"})
    assert response.status_code == 200


@pytest.mark.parametrize("host", ["evil.example", "evil.example:7777", "192.168.1.5:7777", ""])
async def test_other_host_names_are_refused(live: LiveServer, token: str, host: str) -> None:
    """DNS rebinding: a web page whose domain now resolves to 127.0.0.1 is still refused."""
    auth = {"Authorization": f"Bearer {token}"}
    async with httpx.AsyncClient(base_url=live.base_url) as http:
        public = await http.get("/health", headers={"Host": host})
        authed = await http.get("/sessions", headers={"Host": host, **auth})
    for response in (public, authed):
        assert_error(response, 403, "permission")
        assert response.headers["x-santro-contract"] == CONTRACT_VERSION
        assert response.headers["x-content-type-options"] == "nosniff"


async def _ws_handshake_status(live: LiveServer, token: str, host: str) -> int:
    """Raw WebSocket upgrade with a chosen ``Host`` (clients always send the URL's own)."""
    reader, writer = await asyncio.open_connection("127.0.0.1", live.port)
    request = (
        f"GET /api/v1/events?token={token} HTTP/1.1\r\n"
        f"Host: {host}\r\n"
        "Upgrade: websocket\r\nConnection: Upgrade\r\n"
        "Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\nSec-WebSocket-Version: 13\r\n\r\n"
    )
    writer.write(request.encode())
    await writer.drain()
    status_line = await asyncio.wait_for(reader.readline(), timeout=10)
    writer.close()
    return int(status_line.split()[1])


async def test_websocket_with_another_host_is_refused(live: LiveServer, token: str) -> None:
    assert await _ws_handshake_status(live, token, f"127.0.0.1:{live.port}") == 101
    assert await _ws_handshake_status(live, token, "evil.example") == 403


@pytest.mark.parametrize(("method", "path", "body"), AUTHED)
async def test_every_endpoint_requires_token(
    live: LiveServer, method: str, path: str, body: dict[str, Any] | None
) -> None:
    async with httpx.AsyncClient(base_url=live.base_url) as http:
        missing = await http.request(method, path, json=body)
        wrong = await http.request(
            method, path, json=body, headers={"Authorization": "Bearer nope"}
        )
    assert_error(missing, 401, "unauthorized")
    assert_error(wrong, 401, "unauthorized")


async def test_cors_allows_app_origins(live: LiveServer) -> None:
    async with httpx.AsyncClient(base_url=live.base_url) as http:
        for origin in ("tauri://localhost", "http://tauri.localhost", "http://localhost:1420"):
            response = await http.options(
                "/sessions",
                headers={
                    "Origin": origin,
                    "Access-Control-Request-Method": "POST",
                    "Access-Control-Request-Headers": "authorization,content-type",
                },
            )
            assert response.status_code == 200
            assert response.headers["access-control-allow-origin"] == origin
        evil = await http.options(
            "/sessions",
            headers={"Origin": "https://evil.example", "Access-Control-Request-Method": "POST"},
        )
        assert "access-control-allow-origin" not in evil.headers


async def test_unknown_route_uses_error_envelope(api: ContractClient) -> None:
    assert_error(await api.get("/does-not-exist"), 404, "not_found")


# ----------------------------------------------------------------------------- §2 conventions


async def test_pagination_limits_and_cursor(api: ContractClient) -> None:
    for _ in range(4):
        await api.new_session(title="paged")
    first = await api.get("/sessions", params={"limit": 2})
    page = Page[Session].model_validate(first.json())
    assert len(page.items) == 2 and page.next_cursor
    second = Page[Session].model_validate(
        (await api.get("/sessions", params={"limit": 2, "cursor": page.next_cursor})).json()
    )
    assert {s.id for s in page.items}.isdisjoint({s.id for s in second.items})
    stamps = [s.updated_at for s in page.items + second.items]
    assert stamps == sorted(stamps, reverse=True), "lists are newest-first"

    for bad in (0, 201):
        assert_error(await api.get("/sessions", params={"limit": bad}), 422, "validation_error")
    assert_error(
        await api.get("/sessions", params={"cursor": "!!not-a-cursor!!"}), 422, "validation_error"
    )


async def test_ids_and_timestamps(api: ContractClient) -> None:
    raw = (await api.post("/sessions", json={"title": "ids"})).json()
    assert raw["id"].startswith("ses_")
    assert TS.match(raw["created_at"]) and TS.match(raw["updated_at"])


# ----------------------------------------------------------------------------- sessions & messages


async def test_session_crud(api: ContractClient) -> None:
    created = Session.model_validate(await api.new_session(title="Hello", channel="cli"))
    assert (created.title, created.channel, created.message_count) == ("Hello", "cli", 0)
    default = Session.model_validate(await api.new_session())
    assert default.channel == "app" and default.title

    fetched = Session.model_validate((await api.get(f"/sessions/{created.id}")).json())
    assert fetched.id == created.id

    patched = await api.patch(f"/sessions/{created.id}", json={"title": "Renamed"})
    assert Session.model_validate(patched.json()).title == "Renamed"
    assert_error(await api.patch(f"/sessions/{created.id}", json={}), 422, "validation_error")
    assert_error(
        await api.post("/sessions", json={"channel": "carrier-pigeon"}), 422, "validation_error"
    )

    deleted = await api.delete(f"/sessions/{created.id}")
    assert deleted.status_code == 204 and deleted.content == b""
    assert_error(await api.get(f"/sessions/{created.id}"), 404, "not_found")
    assert_error(await api.delete(f"/sessions/{created.id}"), 404, "not_found")


async def test_post_message_runs_and_streams(api: ContractClient) -> None:
    session = await api.new_session(title="chat")
    async with api.events() as stream:
        accepted = MessageAccepted.model_validate(
            await api.send(session["id"], "Summarise my week please")
        )
        assert accepted.run_id.startswith("run_")
        assert accepted.message.role == "user"
        assert accepted.message.run_id == accepted.run_id
        finished = await stream.run_finished(accepted.run_id)
        assert finished.data.model_dump()["status"] == "succeeded"
        run_events = stream.for_run(accepted.run_id)
        assert_run_ordering(run_events)
        started = run_events[0].data.model_dump()
        assert started["message_id"] == accepted.message.id
        assert started["channel"] == "app"
        assert all(e.session_id == session["id"] for e in run_events)
        done = next(e for e in run_events if e.type == "assistant.done")
        reply = Message.model_validate(done.data.model_dump()["message"])
        tokens = [e.data.model_dump()["delta"] for e in run_events if e.type == "assistant.token"]
        assert "".join(tokens) == reply.content
        assert reply.role == "assistant" and reply.run_id == accepted.run_id

    messages = Page[Message].model_validate(
        (await api.get(f"/sessions/{session['id']}/messages")).json()
    )
    ids = [m.id for m in messages.items]
    assert ids[0] == accepted.message.id and reply.id in ids
    stamps = [m.created_at for m in messages.items]
    assert stamps == sorted(stamps), "messages are oldest-first"
    refreshed = Session.model_validate((await api.get(f"/sessions/{session['id']}")).json())
    assert refreshed.message_count == len(messages.items)


async def test_post_message_validation(api: ContractClient) -> None:
    session = await api.new_session()
    path = f"/sessions/{session['id']}/messages"
    assert_error(await api.post(path, json={"content": ""}), 422, "validation_error")
    assert_error(
        await api.post(path, json={"content": "x", "mode": "warp"}), 422, "validation_error"
    )
    assert_error(
        await api.post("/sessions/ses_missing/messages", json={"content": "x"}), 404, "not_found"
    )


async def test_forced_route(api: ContractClient) -> None:
    session = await api.new_session()
    async with api.events() as stream:
        accepted = await api.send(session["id"], "tell me something", mode="agent")
        started = await stream.wait_type("run.started", run_id=accepted["run_id"])
        assert started.data.model_dump()["route"] == "agent"
        await stream.run_finished(accepted["run_id"])


async def test_cancel_unknown_run(api: ContractClient) -> None:
    assert_error(await api.post("/runs/run_missing/cancel"), 404, "not_found")


# ----------------------------------------------------------------------------- approvals & actions


async def test_approvals_and_actions_lists(api: ContractClient) -> None:
    approvals = Page[Approval].model_validate((await api.get("/approvals")).json())
    assert all(a.status in {"pending", "approved", "denied", "expired"} for a in approvals.items)
    pending = Page[Approval].model_validate(
        (await api.get("/approvals", params={"status": "pending"})).json()
    )
    assert all(a.status == "pending" for a in pending.items)
    assert_error(await api.get("/approvals", params={"status": "maybe"}), 422, "validation_error")
    assert_error(
        await api.post("/approvals/apr_missing", json={"decision": "approve"}), 404, "not_found"
    )

    actions = Page[Action].model_validate((await api.get("/actions")).json())
    assert all(len(a.result_summary or "") <= 280 for a in actions.items)
    if actions.items:
        tool = actions.items[0].tool
        filtered = Page[Action].model_validate(
            (await api.get("/actions", params={"tool": tool})).json()
        )
        assert filtered.items and all(a.tool == tool for a in filtered.items)


async def test_actions_filter_by_run(api: ContractClient) -> None:
    session = await api.new_session()
    async with api.events() as stream:
        accepted = await api.send(session["id"], "look this up for me")
        await stream.run_finished(accepted["run_id"])
    by_run = Page[Action].model_validate(
        (await api.get("/actions", params={"run_id": accepted["run_id"]})).json()
    )
    assert by_run.items
    assert all(
        a.run_id == accepted["run_id"] and a.session_id == session["id"] for a in by_run.items
    )
    by_status = Page[Action].model_validate(
        (await api.get("/actions", params={"status": "succeeded"})).json()
    )
    assert all(a.status == "succeeded" for a in by_status.items)


# ----------------------------------------------------------------------------- memory


async def test_fact_crud_emits_memory_events(api: ContractClient) -> None:
    async with api.events() as stream:
        created = await api.post(
            "/memory/facts", json={"kind": "profile", "key": "coffee", "content": "Flat white"}
        )
        assert created.status_code == 201, created.text
        fact = Fact.model_validate(created.json())
        assert fact.id.startswith("fct_") and fact.source == "user"
        await stream.wait_for(
            lambda e: (
                e.type == "memory.updated"
                and e.data.model_dump()["op"] == "created"
                and e.data.model_dump()["fact"]["id"] == fact.id
            )
        )

        listed = Page[Fact].model_validate(
            (await api.get("/memory/facts", params={"kind": "profile", "q": "flat"})).json()
        )
        assert [f.id for f in listed.items] == [fact.id]

        updated = Fact.model_validate(
            (await api.patch(f"/memory/facts/{fact.id}", json={"content": "Cortado"})).json()
        )
        assert updated.content == "Cortado" and updated.key == "coffee"
        assert updated.updated_at >= fact.updated_at

        assert (await api.delete(f"/memory/facts/{fact.id}")).status_code == 204
        await stream.wait_for(
            lambda e: e.type == "memory.updated" and e.data.model_dump()["op"] == "deleted"
        )
    assert_error(await api.delete(f"/memory/facts/{fact.id}"), 404, "not_found")
    assert_error(
        await api.patch(f"/memory/facts/{fact.id}", json={"content": "x"}), 404, "not_found"
    )
    assert_error(
        await api.post("/memory/facts", json={"kind": "gossip", "content": "x"}),
        422,
        "validation_error",
    )


# ----------------------------------------------------------------------------- notifications


async def test_notifications_read_flow(api: ContractClient) -> None:
    unread = Page[Notification].model_validate(
        (await api.get("/notifications", params={"unread": True})).json()
    )
    assert all(not n.read for n in unread.items)
    if unread.items:
        target = unread.items[0]
        marked = Notification.model_validate(
            (await api.post(f"/notifications/{target.id}/read")).json()
        )
        assert marked.read
        again = Page[Notification].model_validate(
            (await api.get("/notifications", params={"unread": True})).json()
        )
        assert target.id not in {n.id for n in again.items}
    assert_error(await api.post("/notifications/ntf_missing/read"), 404, "not_found")


# ----------------------------------------------------------------------------- settings & tools


async def test_settings_deep_partial_patch(api: ContractClient) -> None:
    before = Settings.model_validate((await api.get("/settings")).json())
    async with api.events() as stream:
        response = await api.patch(
            "/settings",
            json={"quiet_hours": {"start": "22:30"}, "watchers": {"jobs": {"keywords": ["rust"]}}},
        )
        assert response.status_code == 200, response.text
        after = Settings.model_validate(response.json())
        await stream.wait_type("settings.updated")
    assert after.quiet_hours.start == "22:30"
    assert after.quiet_hours.end == before.quiet_hours.end, "omitted fields are unchanged"
    assert after.watchers.jobs.keywords == ["rust"]
    assert after.watchers.jobs.interval_s == before.watchers.jobs.interval_s
    assert after.user == before.user
    fetched = Settings.model_validate((await api.get("/settings")).json())
    assert fetched == after

    for bad in (
        {"quiet_hours": {"start": "25:99"}},
        {"voice": {"sensitivity": 2}},
        {"no_such_section": {}},
        {"user": {"timezone": "Mars/Olympus"}},
    ):
        assert_error(await api.patch("/settings", json=bad), 422, "validation_error")


async def test_tools_list_and_toggle(api: ContractClient) -> None:
    tools = [Tool.model_validate(t) for t in (await api.get("/tools")).json()]
    assert_error(await api.patch("/tools/nope.nothing", json={"enabled": True}), 404, "not_found")
    if not tools:  # the real core registers tool servers from P4 on
        return
    for tool in tools:
        assert tool.name.startswith(tool.server + ".")
        assert tool.input_schema.get("type") == "object"
    name = tools[0].name
    off = Tool.model_validate((await api.patch(f"/tools/{name}", json={"enabled": False})).json())
    assert off.enabled is False
    listed = {t["name"]: t for t in (await api.get("/tools")).json()}
    assert listed[name]["enabled"] is False
    await api.patch(f"/tools/{name}", json={"enabled": True})
    assert_error(await api.patch(f"/tools/{name}", json={}), 422, "validation_error")


# ----------------------------------------------------------------------------- voice, briefs, kill


@pytest.mark.parametrize(
    "path", ["/voice/start", "/voice/unmute", "/voice/stop", "/voice/start", "/voice/ptt/stop"]
)
async def test_voice_endpoints_return_status(api: ContractClient, path: str) -> None:
    response = await api.post(path)
    if response.status_code == 200:
        VoiceStatus.model_validate(response.json())
    else:  # voice busy (409) or not installed on this machine (503)
        assert_error(
            response,
            response.status_code,
            {409: "conflict", 503: "unavailable"}[response.status_code],
        )
    health = Health.model_validate((await api.get("/health")).json())
    if not health.voice.available:
        assert health.voice.reason, "unavailable voice must say why"


async def test_voice_devices(api: ContractClient) -> None:
    response = await api.get("/voice/devices")
    if response.status_code == 200:
        devices = VoiceDevices.model_validate(response.json())
        for device in [*devices.input, *devices.output]:
            assert device.id and device.name
    else:  # no voice extra or no audio stack on this machine
        assert_error(response, 503, "unavailable")


async def test_voice_voices_offer_both_genders(api: ContractClient) -> None:
    settings = (await api.get("/settings")).json()
    response = await api.get("/voice/voices")
    assert response.status_code == 200, response.text
    options = [VoiceOption.model_validate(o) for o in response.json()]
    assert {o.gender for o in options} >= {"female", "male"}
    assert [o.id for o in options if o.current] == [settings["models"]["tts_voice"]]
    engine = "piper" if settings["models"]["tts"] == "piper" else "kokoro"
    assert {o.engine for o in options} == {engine}
    female = next(o for o in options if o.gender == "female")
    patched = await api.patch("/settings", json={"models": {"tts_voice": female.id}})
    assert patched.status_code == 200, patched.text
    after = [VoiceOption.model_validate(o) for o in (await api.get("/voice/voices")).json()]
    assert [o.id for o in after if o.current] == [female.id]


async def test_a_voice_set_by_hand_is_listed_first(api: ContractClient) -> None:
    await api.patch(
        "/settings", json={"models": {"tts_voice": "en_GB-northern_english_male-medium"}}
    )
    options = (await api.get("/voice/voices")).json()
    assert options[0]["id"] == "en_GB-northern_english_male-medium"
    assert options[0]["current"] is True and options[0]["gender"] is None


async def test_voice_voices_for_another_engine(api: ContractClient) -> None:
    options = [
        VoiceOption.model_validate(o)
        for o in (await api.get("/voice/voices", params={"engine": "piper"})).json()
    ]
    assert options and {o.engine for o in options} == {"piper"}
    assert all(o.language.startswith("en") for o in options)
    assert_error(await api.get("/voice/voices", params={"engine": "nope"}), 422, "validation_error")


# ----------------------------------------------------------------------------- voice modes (1.7.0)


async def test_modes_list_and_active(api: ContractClient) -> None:
    modes = [VoiceModeInfo.model_validate(m) for m in (await api.get("/modes")).json()]
    assert [m.id for m in modes[:4]] == ["normal", "monster", "light", "work"]
    assert all(m.builtin and not m.overridden for m in modes[:4])
    active = VoiceModeInfo.model_validate((await api.get("/modes/active")).json())
    assert active.id == "normal"
    health = Health.model_validate((await api.get("/health")).json())
    assert health.active_mode == "normal"
    settings = Settings.model_validate((await api.get("/settings")).json())
    assert settings.modes.active == "normal" and settings.modes.confirm_on_switch


async def test_mode_switch_emits_settings_then_mode_changed(api: ContractClient) -> None:
    async with api.events() as stream:
        assert stream.events[0].data.model_dump()["active_mode"]["id"] == "normal"
        response = await api.put("/modes/active", json={"mode": "work", "source": "app"})
        assert response.status_code == 200, response.text
        assert VoiceModeInfo.model_validate(response.json()).id == "work"
        changed = await stream.wait_type("mode.changed")
        data = changed.data.model_dump()
        assert data["previous"] == "normal" and data["mode"]["id"] == "work"
        assert data["source"] == "app"
        types = [e.type for e in stream.events]
        assert types.index("settings.updated") < types.index("mode.changed")
    health = Health.model_validate((await api.get("/health")).json())
    assert health.active_mode == "work"
    again = await api.put("/modes/active", json={"mode": "work"})
    assert again.status_code == 200
    assert_error(await api.put("/modes/active", json={"mode": "pirate"}), 404, "not_found")
    assert_error(await api.put("/modes/active", json={"mode": "Bad Id"}), 422, "validation_error")
    await api.put("/modes/active", json={"mode": "normal"})


async def test_settings_patch_switches_mode(api: ContractClient) -> None:
    async with api.events() as stream:
        patched = await api.patch("/settings", json={"modes": {"active": "light"}})
        assert patched.status_code == 200, patched.text
        changed = await stream.wait_type("mode.changed")
        assert changed.data.model_dump()["source"] == "system"
    await api.put("/modes/active", json={"mode": "normal"})


async def test_mode_edit_and_reset(api: ContractClient) -> None:
    edited = await api.patch(
        "/modes/monster",
        json={"tagline": "Loud and proud.", "tts": {"speed": 0.9}, "fx": {"pitch_semitones": -2}},
    )
    assert edited.status_code == 200, edited.text
    mode = VoiceModeInfo.model_validate(edited.json())
    assert mode.overridden and mode.tagline == "Loud and proud."
    assert mode.tts.speed == 0.9 and mode.fx.pitch_semitones == -2
    assert mode.fx.compressor  # untouched preset fields survive
    assert_error(
        await api.patch("/modes/monster", json={"fx": {"pitch_semitones": 12}}),
        422,
        "validation_error",
    )
    assert_error(await api.patch("/modes/pirate", json={"tagline": "x"}), 404, "not_found")
    reset = VoiceModeInfo.model_validate((await api.post("/modes/monster/reset")).json())
    assert not reset.overridden and reset.tagline != "Loud and proud."
    assert_error(await api.post("/modes/pirate/reset"), 404, "not_found")


async def test_mode_preview(api: ContractClient) -> None:
    response = await api.post("/modes/light/preview", json={"text": "Hello there!"})
    if response.status_code == 202:
        assert response.json() == {"mode": "light", "text": "Hello there!"}
    else:  # voice isn't running here
        assert_error(response, 409, "conflict")
    assert_error(await api.post("/modes/pirate/preview", json={}), 404, "not_found")


async def test_brief_run(api: ContractClient) -> None:
    async with api.events() as stream:
        response = await api.post("/briefs/morning/run")
        assert response.status_code == 202, response.text
        accepted = RunAccepted.model_validate(response.json())
        finished = await stream.run_finished(accepted.run_id)
        assert finished.data.model_dump()["status"] in {"succeeded", "failed"}
        assert_run_ordering(stream.for_run(accepted.run_id))
    assert_error(await api.post("/briefs/midnight/run"), 422, "validation_error")


async def test_kill_returns_counts(api: ContractClient) -> None:
    result = KillResult.model_validate((await api.post("/kill")).json())
    assert result.cancelled_runs >= 0 and result.cancelled_actions >= 0


# ----------------------------------------------------------------------------- §5 websocket


async def test_ws_hello_and_ping(api: ContractClient) -> None:
    async with api.events() as stream:
        hello = stream.events[0]
        assert hello.type == "hello"
        data = hello.data.model_dump()
        assert data["contract_version"] == CONTRACT_VERSION
        assert data["pending_approvals"] >= 0
        assert data["active_mode"]["id"] == "normal"
        assert hello.v == 1 and hello.id.startswith("evt_")
        assert TS.match(stream.raw[0]["ts"])
        await stream.ws.send('{"type": "ping"}')
        await stream.wait_type("pong")
        assert stream.raw[-1]["data"] == {}


async def test_ws_rejects_bad_token(live: LiveServer) -> None:
    with pytest.raises(websockets.ConnectionClosed) as excinfo:
        async with websockets.connect(live.ws_url("wrong")) as ws:
            await asyncio.wait_for(ws.recv(), 5)
    assert excinfo.value.rcvd is not None and excinfo.value.rcvd.code == 4401


async def test_ws_rejects_unknown_client_messages(api: ContractClient) -> None:
    async with api.events() as stream:
        await stream.ws.send('{"type": "subscribe"}')
        error = await stream.wait_type("error")
        assert error.data.model_dump()["code"] == "validation_error"
        await stream.ws.send('{"type": "ping"}')
        await stream.wait_type("pong")


async def test_ws_fans_out_to_all_clients(api: ContractClient) -> None:
    session = await api.new_session()
    async with api.events() as one, api.events() as two:
        accepted = await api.send(session["id"], "hello there")
        await one.run_finished(accepted["run_id"])
        await two.run_finished(accepted["run_id"])
        assert [e.id for e in one.for_run(accepted["run_id"])] == [
            e.id for e in two.for_run(accepted["run_id"])
        ]
