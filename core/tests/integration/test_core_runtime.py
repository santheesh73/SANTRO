"""Real-core behaviour beyond the shared contract suite: runs, approvals, kill, recovery."""

from __future__ import annotations

import asyncio
import contextlib
import tomllib
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
import structlog
import structlog.testing
import websockets

from santro.api.errors import SantroError
from santro.api.schemas import CONTRACT_VERSION
from santro.app import CoreOptions, create_app
from santro.sessions import runs as runs_module
from santro.sessions.runs import RunContext, UnavailableBrain
from santro.tools.approvals import can_approve
from tests.contract.harness import ContractClient, assert_run_ordering, serve

# ----------------------------------------------------------------------------- brains


class ApprovalBrain:
    """Requests an approval for ``tool`` at ``tier`` and replies with the outcome."""

    def __init__(self, tier: str = "write", tool: str = "github.create_issue") -> None:
        self.tier, self.tool = tier, tool

    async def handle(self, ctx: RunContext) -> None:
        action = await ctx.start_action(self.tool, {"repo": "a/b"}, self.tier)  # type: ignore[arg-type]
        approval = await ctx.request_approval(
            action,
            tier=self.tier,
            reason="You asked me to.",
            preview="a/b",  # type: ignore[arg-type]
        )
        if approval.status == "approved":
            await ctx.finish_action(action, "succeeded", summary="done")
        else:
            await ctx.finish_action(action, "denied", summary=approval.status)
        await ctx.reply(f"Approval {approval.status}.")


class SlowBrain:
    async def handle(self, ctx: RunContext) -> None:
        action = await ctx.start_action("notes.list", {}, "read")
        ctx.token("partial ")
        await asyncio.sleep(30)
        await ctx.finish_action(action, "succeeded")


class FailingBrain:
    def __init__(self, exc: Exception) -> None:
        self.exc = exc

    async def handle(self, ctx: RunContext) -> None:
        ctx.step("plan", "about to fail")
        raise self.exc


class NoDoneBrain:
    """Streams tokens but forgets finish_reply(): the run manager must finish it."""

    async def handle(self, ctx: RunContext) -> None:
        ctx.token("hello ")
        ctx.token("there")


# ----------------------------------------------------------------------------- fixtures


@pytest.fixture
def core(tmp_path: Path) -> Callable[..., Any]:
    """``async with core(brain=…) as api`` → client for a real core with that brain."""

    @__import__("contextlib").asynccontextmanager
    async def open_core(**options: Any) -> AsyncIterator[ContractClient]:
        options.setdefault("configure_logs", False)
        app = create_app(CoreOptions(home=tmp_path, **options))
        with serve(app) as live:
            token = (tmp_path / "auth_token").read_text().strip()
            headers = {"Authorization": f"Bearer {token}"}
            async with httpx.AsyncClient(
                base_url=live.base_url, headers=headers, timeout=10
            ) as http:
                yield ContractClient(server=live, token=token, http=http)

    return open_core


# ----------------------------------------------------------------------------- defaults


async def test_without_ollama(core: Callable[..., Any], monkeypatch: pytest.MonkeyPatch) -> None:
    """No model server: fast path still works, LLM runs fail with ``unavailable``."""
    monkeypatch.setenv("SANTRO_OLLAMA_URL", "http://127.0.0.1:9")  # nothing listens here
    async with core() as api:
        health = (await api.get("/health")).json()
        assert health["status"] == "degraded" and health["models_loaded"] == []
        voice = health["voice"]
        assert voice["running"] is False
        assert voice["available"] or voice["reason"], "without the voice extra it must say why"
        session = await api.new_session()
        async with api.events() as stream:
            fast = await api.send(session["id"], "what's the time")
            done = await stream.run_finished(fast["run_id"])
            assert done.data.model_dump()["status"] == "succeeded"
            started = await stream.wait_type("run.started", run_id=fast["run_id"])
            assert started.data.model_dump()["route"] == "fast"

            slow = await api.send(session["id"], "summarise what I worked on this week")
            finished = await stream.run_finished(slow["run_id"])
            assert_run_ordering(stream.for_run(slow["run_id"]))
        error = finished.data.model_dump()["error"]
        assert error["code"] == "unavailable" and "127.0.0.1:9" in error["message"]
        brief = await api.post("/briefs/evening/run")
        assert brief.status_code == 202
        # No voice extra, or no models in this fresh SANTRO_HOME: either way, unavailable.
        assert (await api.post("/voice/start")).json()["error"]["code"] == "unavailable"


async def test_custom_unavailable_brain(core: Callable[..., Any]) -> None:
    async with core(brain=UnavailableBrain("not yet")) as api:
        assert (await api.get("/health")).json()["status"] == "degraded"
        session = await api.new_session()
        async with api.events() as stream:
            accepted = await api.send(session["id"], "hi")
            finished = await stream.run_finished(accepted["run_id"])
        assert finished.data.model_dump()["error"] == {"code": "unavailable", "message": "not yet"}


async def test_token_is_strong_and_required(core: Callable[..., Any], tmp_path: Path) -> None:
    (tmp_path / "auth_token").write_text("dev-token\n")
    async with core() as api:
        assert api.token != "dev-token" and len(api.token) == 64
        async with httpx.AsyncClient(base_url=api.server.base_url) as anon:
            weak = await anon.get("/sessions", headers={"Authorization": "Bearer dev-token"})
            assert weak.status_code == 401


async def test_rejected_tokens_are_logged_without_the_token(core: Callable[..., Any]) -> None:
    bad = "not-the-token-0123456789"
    async with core() as api:
        with structlog.testing.capture_logs() as logs:
            async with httpx.AsyncClient(base_url=api.server.base_url) as anon:
                await anon.get("/sessions")
                await anon.get("/sessions", headers={"Authorization": f"Bearer {bad}"})
            async with websockets.connect(api.server.ws_url(bad)) as ws:
                with contextlib.suppress(websockets.ConnectionClosed):
                    await ws.recv()
    rejected = [entry for entry in logs if entry["event"] == "auth.rejected"]
    assert [(e["method"], e["path"]) for e in rejected] == [
        ("GET", "/api/v1/sessions"),
        ("GET", "/api/v1/sessions"),
        ("WS", "/api/v1/events"),
    ]
    assert [e.get("had_token") for e in rejected[:2]] == [False, True]
    assert bad not in repr(logs), "the attempted token is never logged"


# ----------------------------------------------------------------------------- run lifecycle


async def test_failure_codes_propagate(core: Callable[..., Any]) -> None:
    async with core(brain=FailingBrain(SantroError("timeout", "LLM timed out"))) as api:
        session = await api.new_session()
        async with api.events() as stream:
            accepted = await api.send(session["id"], "x")
            finished = await stream.run_finished(accepted["run_id"])
        assert finished.data.model_dump()["error"] == {
            "code": "timeout",
            "message": "LLM timed out",
        }


async def test_the_log_says_why_a_run_failed_but_not_what_was_said(
    core: Callable[..., Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    # A logger that another test already used is cached, and capture_logs can't see it.
    monkeypatch.setattr(runs_module, "log", structlog.get_logger("test"))
    error = SantroError("unavailable", "no 'my secret plan'", details={"reason": "model_missing"})
    async with core(brain=FailingBrain(error)) as api:
        session = await api.new_session()
        with structlog.testing.capture_logs() as logs:
            async with api.events() as stream:
                accepted = await api.send(session["id"], "x")
                await stream.run_finished(accepted["run_id"])
                await asyncio.sleep(0.05)
    (entry,) = [e for e in logs if e["event"] == "run.finished"]
    assert (entry["status"], entry["error"]) == ("failed", "unavailable")
    assert entry["reason"] == "model_missing" and "secret" not in repr(logs)


async def test_crash_is_internal_without_details(core: Callable[..., Any]) -> None:
    async with core(brain=FailingBrain(RuntimeError("secret stack info"))) as api:
        session = await api.new_session()
        async with api.events() as stream:
            accepted = await api.send(session["id"], "x")
            finished = await stream.run_finished(accepted["run_id"])
        error = finished.data.model_dump()["error"]
        assert error["code"] == "internal" and "secret" not in error["message"]


async def test_unfinished_reply_is_completed(core: Callable[..., Any]) -> None:
    async with core(brain=NoDoneBrain()) as api:
        session = await api.new_session()
        async with api.events() as stream:
            accepted = await api.send(session["id"], "x")
            await stream.run_finished(accepted["run_id"])
            events = stream.for_run(accepted["run_id"])
        assert_run_ordering(events)
        done = next(e for e in events if e.type == "assistant.done")
        assert done.data.model_dump()["message"]["content"] == "hello there"


async def test_cancel_mid_reply_marks_interrupted_and_cancels_actions(
    core: Callable[..., Any],
) -> None:
    async with core(brain=SlowBrain()) as api:
        session = await api.new_session()
        async with api.events() as stream:
            accepted = await api.send(session["id"], "x")
            await stream.wait_type("assistant.token")
            assert (await api.post(f"/runs/{accepted['run_id']}/cancel")).status_code == 202
            finished = await stream.run_finished(accepted["run_id"])
            events = stream.for_run(accepted["run_id"])
        assert finished.data.model_dump()["status"] == "cancelled"
        assert_run_ordering(events)
        done = next(e for e in events if e.type == "assistant.done")
        assert done.data.model_dump()["message"]["meta"]["interrupted"] is True
        action = next(e for e in events if e.type == "tool.finished").data.model_dump()["action"]
        assert action["status"] == "cancelled"
        assert (await api.post(f"/runs/{accepted['run_id']}/cancel")).status_code == 409
        messages = (await api.get(f"/sessions/{session['id']}/messages")).json()["items"]
        assert messages[-1]["content"] == "partial "


async def test_delete_session_cancels_its_runs(core: Callable[..., Any]) -> None:
    async with core(brain=SlowBrain()) as api:
        session = await api.new_session()
        async with api.events() as stream:
            accepted = await api.send(session["id"], "x")
            await stream.wait_type("assistant.token")
            assert (await api.delete(f"/sessions/{session['id']}")).status_code == 204
            finished = await stream.run_finished(accepted["run_id"])
        assert finished.data.model_dump()["status"] == "cancelled"


# ----------------------------------------------------------------------------- approvals


def test_approval_channel_rules() -> None:
    assert can_approve("dangerous", "app")
    for channel in ("voice", "telegram", "cli", "system"):
        assert not can_approve("dangerous", channel)  # type: ignore[arg-type]
    for channel in ("app", "voice", "telegram", "cli"):
        assert can_approve("write", channel)  # type: ignore[arg-type]
    assert not can_approve("write", "system")


@pytest.mark.parametrize(("decision", "expected"), [("approve", "approved"), ("deny", "denied")])
async def test_approval_flow(core: Callable[..., Any], decision: str, expected: str) -> None:
    async with core(brain=ApprovalBrain("dangerous", "shell.run")) as api:
        session = await api.new_session()
        async with api.events() as stream:
            hello = stream.events[0].data.model_dump()
            assert hello["pending_approvals"] == 0
            accepted = await api.send(session["id"], "run it")
            requested = (await stream.wait_type("approval.requested")).data.model_dump()
            approval = requested["approval"]
            assert approval["voice_allowed"] is False and approval["tier"] == "dangerous"
            pending = (await api.get("/approvals", params={"status": "pending"})).json()["items"]
            assert [a["id"] for a in pending] == [approval["id"]]
            decided = await api.post(f"/approvals/{approval['id']}", json={"decision": decision})
            assert decided.json()["status"] == expected
            assert decided.json()["resolved_by"] == "app"
            again = await api.post(f"/approvals/{approval['id']}", json={"decision": "approve"})
            assert again.status_code == 409
            await stream.run_finished(accepted["run_id"])
            events = stream.for_run(accepted["run_id"])
        assert_run_ordering(events)
        reply = next(e for e in events if e.type == "assistant.done").data.model_dump()
        assert reply["message"]["content"] == f"Approval {expected}."


async def test_dangerous_cannot_be_approved_from_voice(core: Callable[..., Any]) -> None:
    async with core(brain=ApprovalBrain("dangerous", "shell.run")) as api:
        session = await api.new_session()
        async with api.events() as stream:
            await api.send(session["id"], "run it")
            requested = (await stream.wait_type("approval.requested")).data.model_dump()
            approvals = api.server.app.state.services.approvals
            with pytest.raises(SantroError) as excinfo:
                await api.server.in_core(
                    approvals.decide(requested["approval"]["id"], approve=True, channel="voice")
                )
            assert excinfo.value.code == "permission"
            with pytest.raises(SantroError):
                await api.server.in_core(
                    approvals.decide(requested["approval"]["id"], approve=True, channel="telegram")
                )
            denied = await api.server.in_core(
                approvals.decide(requested["approval"]["id"], approve=False, channel="voice")
            )
            assert denied.status == "denied" and denied.resolved_by == "voice"


async def test_rest_decisions_carry_their_channel(core: Callable[..., Any]) -> None:
    async with core(brain=ApprovalBrain("dangerous", "shell.run")) as api:
        session = await api.new_session()
        async with api.events() as stream:
            await api.send(session["id"], "run it")
            requested = (await stream.wait_type("approval.requested")).data.model_dump()
            url = f"/approvals/{requested['approval']['id']}"
            for channel in ("telegram", "cli"):
                refused = await api.post(url, json={"decision": "approve", "channel": channel})
                assert refused.status_code == 403
                assert refused.json()["error"]["code"] == "permission"
            bad = await api.post(url, json={"decision": "approve", "channel": "voice"})
            assert bad.status_code == 422, "voice decides in-process, never over REST"
            denied = await api.post(url, json={"decision": "deny", "channel": "cli"})
            assert denied.json()["resolved_by"] == "cli"


async def test_write_can_be_approved_from_telegram(core: Callable[..., Any]) -> None:
    async with core(brain=ApprovalBrain("write")) as api:
        session = await api.new_session()
        async with api.events() as stream:
            accepted = await api.send(session["id"], "file it")
            requested = (await stream.wait_type("approval.requested")).data.model_dump()
            approvals = api.server.app.state.services.approvals
            approved = await api.server.in_core(
                approvals.decide(requested["approval"]["id"], approve=True, channel="telegram")
            )
            assert approved.status == "approved" and approved.voice_allowed
            await stream.run_finished(accepted["run_id"])


async def test_approval_expires(core: Callable[..., Any]) -> None:
    async with core(brain=ApprovalBrain(), approval_ttl_s=0.2) as api:
        session = await api.new_session()
        async with api.events() as stream:
            accepted = await api.send(session["id"], "x")
            resolved = (await stream.wait_type("approval.resolved")).data.model_dump()
            assert resolved["approval"]["status"] == "expired"
            assert resolved["approval"]["resolved_by"] is None
            await stream.run_finished(accepted["run_id"])
            events = stream.for_run(accepted["run_id"])
        assert_run_ordering(events)
        action = next(e for e in events if e.type == "tool.finished").data.model_dump()["action"]
        assert action["status"] == "denied"


# ----------------------------------------------------------------------------- kill & recovery


async def test_kill_is_fast_and_total(core: Callable[..., Any]) -> None:
    async with core(brain=ApprovalBrain()) as api:
        services = api.server.app.state.services
        services.runs.brain = SlowBrain()
        session = await api.new_session()
        async with api.events() as stream:
            slow = await api.send(session["id"], "slow")
            await stream.wait_type("assistant.token")
            gated_msg, gated = await api.server.in_core(
                services.runs.submit(session["id"], "gated", brain=ApprovalBrain())
            )
            await stream.wait_type("approval.requested")
            loop = asyncio.get_running_loop()
            started = loop.time()
            result = (await api.post("/kill")).json()
            elapsed = loop.time() - started
            assert elapsed < 0.5, f"kill took {elapsed:.3f}s"
            assert result["cancelled_runs"] == 2
            assert result["cancelled_actions"] >= 2
            assert result["voice_stopped"] is False
            for run_id in (slow["run_id"], gated):
                finished = await stream.run_finished(run_id)
                assert finished.data.model_dump()["status"] == "cancelled"
                assert_run_ordering(stream.for_run(run_id))
        assert gated_msg.run_id == gated
        assert (await api.get("/approvals", params={"status": "pending"})).json()["items"] == []
        running = (await api.get("/actions", params={"status": "running"})).json()["items"]
        assert running == []


async def test_restart_recovers_stale_state(core: Callable[..., Any]) -> None:
    async with core(brain=SlowBrain()) as api:
        session = await api.new_session()
        services = api.server.app.state.services
        # Simulate a crash: stop the task without letting the run finish cleanly.
        _, run_id = await api.server.in_core(services.runs.submit(session["id"], "x"))
        await asyncio.sleep(0.05)
        services.runs._active.clear()
    async with core() as api:
        actions = (await api.get("/actions", params={"run_id": run_id})).json()["items"]
        assert actions and all(a["status"] == "cancelled" for a in actions)


# ----------------------------------------------------------------------------- settings & tools


async def test_settings_patch_persists(core: Callable[..., Any], tmp_path: Path) -> None:
    async with core() as api:
        response = await api.patch("/settings", json={"user": {"city": "Chennai"}})
        assert response.status_code == 200 and response.json()["user"]["city"] == "Chennai"
    assert tomllib.loads((tmp_path / "santro.toml").read_text())["user"]["city"] == "Chennai"
    async with core() as api:
        assert (await api.get("/settings")).json()["user"]["city"] == "Chennai"


async def test_tool_toggle_survives_reregistration(core: Callable[..., Any]) -> None:
    from santro.api.schemas import Tool

    tool = Tool(
        name="notes.list",
        server="notes",
        description="List notes.",
        tier="read",
        untrusted_output=False,
        enabled=True,
        input_schema={"type": "object"},
    )
    async with core() as api:
        catalog = api.server.app.state.services.tools
        await catalog.register(tool)
        off = await api.patch("/tools/notes.list", json={"enabled": False})
        assert off.json()["enabled"] is False
        assert (await catalog.register(tool)).enabled is False
        listed = {t["name"]: t["enabled"] for t in (await api.get("/tools")).json()}
        assert listed == {"notes.list": False}


async def test_unhandled_error_is_a_json_500(core: Callable[..., Any]) -> None:
    async with core() as api:
        services = api.server.app.state.services

        async def boom(*_a: object, **_k: object) -> None:
            raise RuntimeError("kaboom")

        services.sessions.list = boom
        response = await api.get("/sessions")
        assert response.status_code == 500
        assert response.json() == {
            "error": {"code": "internal", "message": "Internal server error"}
        }
        assert response.headers["x-santro-contract"] == CONTRACT_VERSION


# ----------------------------------------------------------------------------- voices


async def test_asking_for_a_female_voice(core: Callable[..., Any], tmp_path: Path) -> None:
    """The fast path switches ``models.tts_voice`` once the voice is downloaded, and says so
    when it isn't; the voice process hears about it through ``settings.updated``."""

    async def ask(api: ContractClient, text: str) -> tuple[str, list[str]]:
        session = await api.new_session()
        async with api.events() as stream:
            accepted = await api.send(session["id"], text)
            await stream.run_finished(accepted["run_id"])
            events = stream.for_run(accepted["run_id"])
            types = [e.type for e in stream.events]
        done = next(e for e in events if e.type == "assistant.done")
        return done.data.model_dump()["message"]["content"], types

    async with core() as api:
        assert (await api.get("/settings")).json()["models"]["tts_voice"] == "en_GB-alan-medium"
        reply, types = await ask(api, "use a female voice")
        assert "isn't downloaded yet" in reply and "settings.updated" not in types
        assert (await api.get("/settings")).json()["models"]["tts_voice"] == "en_GB-alan-medium"

        jenny = tmp_path / "models" / "voice" / "piper" / "en_GB-jenny_dioco-medium.onnx"
        jenny.parent.mkdir(parents=True, exist_ok=True)
        jenny.write_bytes(b"onnx")
        jenny.with_suffix(".onnx.json").write_text("{}")
        reply, types = await ask(api, "Switch to a female voice")
        assert reply == "Okay, I'll speak as Jenny now, a female voice."
        assert "settings.updated" in types
        assert (await api.get("/settings")).json()["models"]["tts_voice"] == (
            "en_GB-jenny_dioco-medium"
        )
        reply, _ = await ask(api, "speak in a woman's voice")
        assert reply.startswith("I'm already speaking as Jenny")
    saved = tomllib.loads((tmp_path / "santro.toml").read_text())
    assert saved["models"]["tts_voice"] == "en_GB-jenny_dioco-medium"
