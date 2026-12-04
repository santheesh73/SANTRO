"""Mock-only behaviour (contract §11): seed data, scripted runs, voice, debug endpoints."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

import httpx
import pytest

from santro.api.schemas import Approval, KillResult, Notification, Page, VoiceStatus
from tests.contract.conftest import mock_server
from tests.contract.harness import ContractClient, assert_run_ordering, serve


@pytest.fixture
def target() -> str:
    """Mock-only scenarios: override the parametrized contract target."""
    return "mock"


@pytest.fixture
def custom_api(
    mock_app_factory: Callable[..., Any],
) -> Callable[..., Any]:
    """``async with custom_api(approval_ttl_s=0.3) as api`` → client for a tuned mock."""

    def open_client(**overrides: Any) -> Any:
        return _client(mock_app_factory(**overrides))

    return open_client


@contextlib.asynccontextmanager
async def _client(app: Any) -> AsyncIterator[ContractClient]:
    with serve(app) as live:
        headers = {"Authorization": f"Bearer {mock_server.DEV_TOKEN}"}
        async with httpx.AsyncClient(base_url=live.base_url, headers=headers, timeout=10) as http:
            yield ContractClient(server=live, token=mock_server.DEV_TOKEN, http=http)


# ----------------------------------------------------------------------------- seed & token


async def test_seed_counts(api: ContractClient) -> None:
    sessions = (await api.get("/sessions")).json()["items"]
    assert len(sessions) == 3
    total_messages = 0
    for session in sessions:
        total_messages += len(
            (await api.get(f"/sessions/{session['id']}/messages")).json()["items"]
        )
    assert total_messages == 10
    assert len((await api.get("/memory/facts")).json()["items"]) == 5
    assert len((await api.get("/notifications")).json()["items"]) == 4
    assert len((await api.get("/actions")).json()["items"]) == 8
    assert len((await api.get("/approvals")).json()["items"]) == 0


async def test_dev_token_file_written_when_missing(api: ContractClient, tmp_path: Path) -> None:
    assert (tmp_path / "auth_token").read_text().strip() == mock_server.DEV_TOKEN


async def test_existing_token_file_is_accepted_and_kept(
    tmp_path: Path, mock_app_factory: Callable[..., Any]
) -> None:
    (tmp_path / "auth_token").write_text("a-real-core-token-that-is-long-enough\n")
    with serve(mock_app_factory()) as live:
        async with httpx.AsyncClient(base_url=live.base_url) as http:
            for token in (mock_server.DEV_TOKEN, "a-real-core-token-that-is-long-enough"):
                response = await http.get("/sessions", headers={"Authorization": f"Bearer {token}"})
                assert response.status_code == 200
    assert (tmp_path / "auth_token").read_text().strip() == "a-real-core-token-that-is-long-enough"


# ----------------------------------------------------------------------------- scripted runs


async def test_default_script_shape(api: ContractClient) -> None:
    session = await api.new_session()
    async with api.events() as stream:
        accepted = await api.send(session["id"], "what's new with the project?")
        await stream.run_finished(accepted["run_id"])
        events = stream.for_run(accepted["run_id"])
        # auto-title follows the run
        updated = await stream.wait_type("session.updated")
    assert_run_ordering(events)
    types = [e.type for e in events]
    assert types[1] == "agent.step" and events[1].data.model_dump()["kind"] == "recall"
    assert 1 <= types.count("tool.started") <= 2
    assert types.count("tool.started") == types.count("tool.finished")
    assert 30 <= types.count("assistant.token") <= 60
    assert updated.data.model_dump()["session"]["title"] != "New chat"


@pytest.mark.parametrize(
    ("content", "tool", "tier", "voice_allowed"),
    [
        ("please approve filing an issue", "github.create_issue", "write", True),
        ("approve running a shell command", "shell.run", "dangerous", False),
    ],
)
async def test_approve_script_approved(
    api: ContractClient, content: str, tool: str, tier: str, voice_allowed: bool
) -> None:
    session = await api.new_session()
    async with api.events() as stream:
        accepted = await api.send(session["id"], content)
        requested = await stream.wait_type("approval.requested")
        approval = Approval.model_validate(requested.data.model_dump()["approval"])
        assert (approval.tool, approval.tier, approval.voice_allowed) == (tool, tier, voice_allowed)
        assert approval.status == "pending" and approval.run_id == accepted["run_id"]
        assert approval.expires_at > approval.created_at

        pending = Page[Approval].model_validate(
            (await api.get("/approvals", params={"status": "pending"})).json()
        )
        assert [a.id for a in pending.items] == [approval.id]

        decided = await api.post(f"/approvals/{approval.id}", json={"decision": "approve"})
        assert decided.status_code == 200
        assert Approval.model_validate(decided.json()).resolved_by == "app"
        conflict = await api.post(f"/approvals/{approval.id}", json={"decision": "deny"})
        assert conflict.status_code == 409 and conflict.json()["error"]["code"] == "conflict"

        await stream.run_finished(accepted["run_id"])
        events = stream.for_run(accepted["run_id"])
    assert_run_ordering(events)
    types = [e.type for e in events]
    assert types.index("tool.started") < types.index("approval.requested")
    assert types.index("approval.resolved") < types.index("tool.finished")
    finished_action = next(e for e in events if e.type == "tool.finished")
    assert finished_action.data.model_dump()["action"]["status"] == "succeeded"


async def test_mock_enforces_app_only_approvals(api: ContractClient) -> None:
    session = await api.new_session()
    async with api.events() as stream:
        accepted = await api.send(session["id"], "approve a dangerous shell command")
        requested = await stream.wait_type("approval.requested")
        url = f"/approvals/{requested.data.model_dump()['approval']['id']}"
        refused = await api.post(url, json={"decision": "approve", "channel": "telegram"})
        assert refused.status_code == 403 and refused.json()["error"]["code"] == "permission"
        denied = await api.post(url, json={"decision": "deny", "channel": "telegram"})
        assert Approval.model_validate(denied.json()).resolved_by == "telegram"
        await stream.run_finished(accepted["run_id"])

    session = await api.new_session()
    async with api.events() as stream:
        accepted = await api.send(session["id"], "approve filing an issue")
        requested = await stream.wait_type("approval.requested")
        url = f"/approvals/{requested.data.model_dump()['approval']['id']}"
        approved = await api.post(url, json={"decision": "approve", "channel": "cli"})
        assert Approval.model_validate(approved.json()).resolved_by == "cli"
        await stream.run_finished(accepted["run_id"])


async def test_approve_script_denied(api: ContractClient) -> None:
    session = await api.new_session()
    async with api.events() as stream:
        accepted = await api.send(session["id"], "approve this please")
        requested = await stream.wait_type("approval.requested")
        approval_id = requested.data.model_dump()["approval"]["id"]
        await api.post(f"/approvals/{approval_id}", json={"decision": "deny", "note": "no"})
        finished = await stream.run_finished(accepted["run_id"])
        events = stream.for_run(accepted["run_id"])
    assert finished.data.model_dump()["status"] == "succeeded"
    action = next(e for e in events if e.type == "tool.finished").data.model_dump()["action"]
    assert action["status"] == "denied"


async def test_approve_script_expires(custom_api: Callable[..., Any]) -> None:
    async with custom_api(approval_ttl_s=0.3) as api:
        session = await api.new_session()
        async with api.events() as stream:
            accepted = await api.send(session["id"], "approve it")
            resolved = await stream.wait_type("approval.resolved")
            assert resolved.data.model_dump()["approval"]["status"] == "expired"
            assert resolved.data.model_dump()["approval"]["resolved_by"] is None
            await stream.run_finished(accepted["run_id"])
            assert_run_ordering(stream.for_run(accepted["run_id"]))
        approval_id = resolved.data.model_dump()["approval"]["id"]
        late = await api.post(f"/approvals/{approval_id}", json={"decision": "approve"})
        assert late.status_code == 409


async def test_fail_script(api: ContractClient) -> None:
    session = await api.new_session()
    async with api.events() as stream:
        accepted = await api.send(session["id"], "this should fail")
        finished = await stream.run_finished(accepted["run_id"])
        events = stream.for_run(accepted["run_id"])
    data = finished.data.model_dump()
    assert data["status"] == "failed" and data["error"]["code"] == "internal"
    assert "assistant.done" not in [e.type for e in events]
    assert_run_ordering(events)


async def test_slow_script_can_be_cancelled(api: ContractClient) -> None:
    session = await api.new_session()
    async with api.events() as stream:
        accepted = await api.send(session["id"], "do something slow")
        await stream.wait_for(lambda e: e.type == "agent.step" and "step 2/10" in str(e.data))
        cancel = await api.post(f"/runs/{accepted['run_id']}/cancel")
        assert cancel.status_code == 202 and cancel.json() == {"run_id": accepted["run_id"]}
        finished = await stream.run_finished(accepted["run_id"])
        events = stream.for_run(accepted["run_id"])
    data = finished.data.model_dump()
    assert data["status"] == "cancelled" and data["error"]["code"] == "cancelled"
    assert_run_ordering(events)
    again = await api.post(f"/runs/{accepted['run_id']}/cancel")
    assert again.status_code == 409


async def test_slow_script_takes_ten_steps(api: ContractClient) -> None:
    session = await api.new_session()
    async with api.events() as stream:
        accepted = await api.send(session["id"], "slow please")
        await stream.run_finished(accepted["run_id"])
        steps = [e for e in stream.for_run(accepted["run_id"]) if e.type == "agent.step"]
    assert sum("/10" in e.data.model_dump()["text"] for e in steps) == 10


async def test_cancel_mid_reply_still_sends_done(custom_api: Callable[..., Any]) -> None:
    # Normal speed: the ~45-token default reply streams for ~1.4 s, so the cancel lands mid-reply
    # even on slow CI runners.
    async with custom_api(speed=1.0) as api:
        session = await api.new_session()
        async with api.events() as stream:
            accepted = await api.send(session["id"], "tell me about the project")
            await stream.wait_type("assistant.token")
            await api.post(f"/runs/{accepted['run_id']}/cancel")
            finished = await stream.run_finished(accepted["run_id"])
            events = stream.for_run(accepted["run_id"])
    assert finished.data.model_dump()["status"] == "cancelled"
    assert_run_ordering(events)
    done = next(e for e in events if e.type == "assistant.done")
    assert done.data.model_dump()["message"]["meta"]["interrupted"] is True


# ----------------------------------------------------------------------------- kill


async def test_kill_cancels_runs_and_pending_approvals(api: ContractClient) -> None:
    session = await api.new_session()
    async with api.events() as stream:
        slow = await api.send(session["id"], "slow job")
        gated = await api.send(session["id"], "approve something")
        await stream.wait_type("approval.requested")
        started = asyncio.get_running_loop().time()
        result = KillResult.model_validate((await api.post("/kill")).json())
        assert asyncio.get_running_loop().time() - started < 0.5, "kill must be fast"
        assert result.cancelled_runs == 2
        assert result.cancelled_actions >= 1
        for run_id in (slow["run_id"], gated["run_id"]):
            finished = await stream.run_finished(run_id)
            assert finished.data.model_dump()["status"] == "cancelled"
            assert_run_ordering(stream.for_run(run_id))
        expired = await stream.wait_type("approval.resolved")
        assert expired.data.model_dump()["approval"]["status"] == "expired"
    assert (await api.get("/approvals", params={"status": "pending"})).json()["items"] == []


# ----------------------------------------------------------------------------- voice


async def test_ptt_cycle_emits_voice_events(api: ContractClient) -> None:
    async with api.events() as stream:
        status = VoiceStatus.model_validate((await api.post("/voice/ptt/start")).json())
        assert status.state == "listening"
        await stream.wait_type("voice.state", state="listening")
        await stream.wait_for(
            lambda e: e.type == "voice.level" and e.data.model_dump()["source"] == "mic"
        )
        await stream.wait_type("stt.partial")
        stopped = VoiceStatus.model_validate((await api.post("/voice/ptt/stop")).json())
        assert stopped.state == "thinking"
        final = await stream.wait_type("stt.final")
        run_started = await stream.wait_type(
            "run.started", message_id=final.data.model_dump()["message_id"]
        )
        assert run_started.data.model_dump()["channel"] == "voice"
        await stream.wait_type("voice.state", state="speaking")
        await stream.wait_for(
            lambda e: e.type == "voice.level" and e.data.model_dump()["source"] == "tts"
        )
        await stream.wait_type("voice.state", state="idle")


async def test_voice_state_machine(api: ContractClient) -> None:
    muted = VoiceStatus.model_validate((await api.post("/voice/mute")).json())
    assert muted.state == "muted"
    assert (await api.post("/voice/ptt/start")).status_code == 409
    assert VoiceStatus.model_validate((await api.post("/voice/unmute")).json()).state == "idle"
    stopped = VoiceStatus.model_validate((await api.post("/voice/stop")).json())
    assert (stopped.running, stopped.state) == (False, "disabled")
    assert (await api.post("/voice/ptt/start")).status_code == 409
    started = VoiceStatus.model_validate((await api.post("/voice/start")).json())
    assert (started.running, started.state) == (True, "idle")
    health = (await api.get("/health")).json()
    assert health["voice"]["running"] is True


async def test_kill_stops_voice(api: ContractClient) -> None:
    await api.post("/voice/ptt/start")
    result = KillResult.model_validate((await api.post("/kill")).json())
    assert result.voice_stopped is True
    assert (await api.get("/health")).json()["voice"]["state"] == "idle"


# ----------------------------------------------------------------------------- debug endpoints


async def test_mock_notify(api: ContractClient) -> None:
    async with api.events() as stream:
        response = await api.post(
            "/mock/notify", json={"kind": "ci", "title": "CI failed", "priority": "high"}
        )
        assert response.status_code == 201
        notification = Notification.model_validate(response.json())
        event = await stream.wait_type("notification")
        assert event.data.model_dump()["notification"]["id"] == notification.id
    listed = (await api.get("/notifications", params={"unread": True})).json()["items"]
    assert notification.id in {n["id"] for n in listed}


async def test_mock_voice_cycle(api: ContractClient) -> None:
    async with api.events() as stream:
        assert (await api.post("/mock/voice-cycle")).status_code == 200
        await stream.wait_type("voice.state", state="listening")
        await stream.wait_type("stt.final")
        await stream.wait_type("voice.state", state="idle", timeout=15)


async def test_mock_error(api: ContractClient) -> None:
    async with api.events() as stream:
        response = await api.post("/mock/error", json={"code": "unavailable", "message": "boom"})
        assert response.status_code == 202
        event = await stream.wait_type("error")
        assert event.data.model_dump() == {"code": "unavailable", "message": "boom", "run_id": None}


async def test_mock_endpoints_not_in_openapi(api: ContractClient) -> None:
    app = mock_server.create_mock_app(mock_server.MockConfig(write_token_file=False))
    assert not [p for p in app.openapi()["paths"] if "/mock/" in p]


async def test_ws_idle_timeout(custom_api: Callable[..., Any]) -> None:
    async with custom_api(ws_idle_timeout_s=0.3) as api, api.events() as stream:
        await asyncio.sleep(0.8)
        assert stream.closed_code == 1001
