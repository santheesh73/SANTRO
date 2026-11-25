"""The core ↔ voice bridge: a real core spawns a real ``python -m voice --fake`` process and they
talk over ZeroMQ on 127.0.0.1. Fake engines replay WAV fixtures and scripted transcripts."""

from __future__ import annotations

import contextlib
import json
import os
import subprocess
import sys
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import BaseModel, ConfigDict

from santro.api.errors import SantroError
from santro.api.schemas import Settings
from santro.app import CoreOptions, create_app
from santro.brain.fake_llm import FakeLLM, FakeTurn
from santro.config.paths import get_paths
from santro.config.settings import SettingsStore
from santro.tools.local import LocalTools
from santro.tools.types import ToolResult
from santro.voice_bridge.client import VoiceBridge, approval_answer, voice_extra_missing
from santro.voice_bridge.config import voice_config
from tests.contract.harness import ContractClient, EventStream, serve
from tests.voice.conftest import fixture
from voice.ipc import TOKEN_ENV


def voice_command(*transcripts: str, wavs: tuple[str, ...] = ("command",)) -> list[str]:
    argv = [sys.executable, "-m", "voice", "--fake", "--speed", "2"]
    for name in wavs:
        argv += ["--input-wav", str(fixture(name))]
    for text in transcripts:
        argv += ["--fake-transcript", text]
    return argv


class NoteArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str


def note_tools(written: list[str]) -> LocalTools:
    async def save(args: BaseModel) -> ToolResult:
        assert isinstance(args, NoteArgs)
        written.append(args.text)
        return ToolResult(content="saved", summary="Saved the note")

    tools = LocalTools()
    tools.register("notes.save", description="Save a note.", tier="write", model=NoteArgs, fn=save)
    return tools


@pytest.fixture
def open_core(tmp_path: Path) -> Callable[..., Any]:
    @contextlib.asynccontextmanager
    async def opener(
        fake: FakeLLM, command: list[str], **options: Any
    ) -> AsyncIterator[ContractClient]:
        app = create_app(
            CoreOptions(
                home=tmp_path,
                fake_llm=fake,
                voice_command=command,
                ingest=False,
                configure_logs=False,
                **options,
            )
        )
        with serve(app) as live:
            token = (tmp_path / "auth_token").read_text().strip()
            async with httpx.AsyncClient(
                base_url=live.base_url, headers={"Authorization": f"Bearer {token}"}, timeout=60
            ) as http:
                yield ContractClient(server=live, token=token, http=http)

    return opener


def data(event: Any) -> dict[str, Any]:
    result: dict[str, Any] = event.data.model_dump()
    return result


async def wait_state(stream: EventStream, state: str, timeout: float = 30) -> None:
    await stream.wait_type("voice.state", timeout=timeout, state=state)


async def test_utterance_becomes_a_spoken_voice_run(open_core: Callable[..., Any]) -> None:
    fake = FakeLLM()
    fake.push(FakeTurn(text="It's sunny in Chennai. About 31 degrees."))
    command = voice_command("what is the weather in chennai today")
    async with open_core(fake, command) as api, api.events() as stream:
        started = (await api.post("/voice/start")).json()
        assert started["running"] is True and started["available"] is True, started
        final = data(await stream.wait_type("stt.final", timeout=30))
        assert final["text"] == "what is the weather in chennai today"
        run = data(await stream.wait_type("run.started", timeout=10))
        assert (run["channel"], run["message_id"]) == ("voice", final["message_id"])
        await stream.run_finished(run["run_id"], timeout=20)
        await wait_state(stream, "speaking")
        await wait_state(stream, "idle")
        sessions = (await api.get("/sessions")).json()["items"]
        voice_session = next(s for s in sessions if s["title"] == "Voice")
        assert voice_session["channel"] == "voice"
        assert stream.of_type("stt.partial"), "partials are streamed while listening"
        levels = {data(e)["source"] for e in stream.of_type("voice.level")}
        assert levels <= {"mic", "tts"} and "mic" in levels

        health = (await api.get("/health")).json()
        assert health["voice"]["running"] is True
        assert (await api.post("/voice/mute")).json()["state"] == "muted"
        assert (await api.post("/voice/unmute")).json()["state"] == "idle"
        stopped = (await api.post("/voice/stop")).json()
        assert (stopped["running"], stopped["state"]) == (False, "disabled")
        conflict = await api.post("/voice/mute")
        assert conflict.status_code == 409


async def test_write_approval_by_voice(open_core: Callable[..., Any]) -> None:
    written: list[str] = []
    fake = FakeLLM()
    fake.push(
        FakeTurn(tool_calls=[("notes__save", {"text": "buy milk"})]),
        FakeTurn(text="Saved."),
    )
    command = voice_command("note to buy milk", "yes please", wavs=("command", "command"))
    async with open_core(fake, command, tools=note_tools(written)) as api, api.events() as stream:
        await api.post("/voice/start")
        approval = data(await stream.wait_type("approval.requested", timeout=40))["approval"]
        assert (approval["tier"], approval["voice_allowed"]) == ("write", True)
        resolved = data(await stream.wait_type("approval.resolved", timeout=40))["approval"]
        assert (resolved["status"], resolved["resolved_by"]) == ("approved", "voice")
        await stream.run_finished(approval["run_id"], timeout=20)
    assert written == ["buy milk"]


async def test_missing_models_make_voice_unavailable(open_core: Callable[..., Any]) -> None:
    real = [sys.executable, "-m", "voice"]  # no --fake: needs downloaded models
    async with open_core(FakeLLM(), real) as api:
        response = await api.post("/voice/start")
        assert response.status_code == 503
        assert "python -m voice setup" in response.json()["error"]["message"]
        health = (await api.get("/health")).json()["voice"]
        assert health["available"] is False and "setup" in health["reason"]


def test_process_refuses_to_run_without_a_token(tmp_path: Path) -> None:
    env = {k: v for k, v in os.environ.items() if k != TOKEN_ENV}
    result = subprocess.run(
        [sys.executable, "-m", "voice", "--fake"],
        capture_output=True,
        text=True,
        env=env,
        stdin=subprocess.DEVNULL,
        timeout=60,
    )
    handshake = json.loads(result.stdout.splitlines()[0])
    assert handshake["ok"] is False and TOKEN_ENV in handshake["reason"]
    assert result.returncode == 2


async def test_server_rejects_a_wrong_token() -> None:
    from voice.ipc import Status
    from voice.server import VoiceServer

    server = VoiceServer("s" * 32)
    try:
        reply = await server.handle(Status(token="wrong" * 8))
        assert (reply.ok, reply.error) == (False, "bad token")
        assert (await server.handle(Status(token="s" * 32))).error == "not configured"
        assert server.handshake.pub and server.handshake.pub.startswith("tcp://127.0.0.1:")
    finally:
        await server.aclose()


# ----------------------------------------------------------------------------- units


@pytest.mark.parametrize(
    ("text", "answer"),
    [
        ("Yes.", True),
        ("yeah go ahead", True),
        ("Okay, do it", True),
        ("no", False),
        ("Nope, cancel that", False),
        ("don't", False),
        ("what's the weather", None),
        ("yes I would like you to book a table for four at seven", None),
    ],
)
def test_approval_answer(text: str, answer: bool | None) -> None:
    assert approval_answer(text) is answer


def test_voice_config_follows_profile(tmp_path: Path) -> None:
    paths = get_paths(tmp_path)
    store = SettingsStore(paths, environ={})
    lite = voice_config(store.load(), paths)
    assert (lite.profile, lite.tts_engine, lite.stt_model, lite.stt_device) == (
        "lite",
        "piper",
        "base",
        "cpu",
    )
    assert lite.model_dir == str(tmp_path / "models" / "voice")
    data = store.settings.model_dump()
    data["profile"] = "turbo"
    data["models"] = {**data["models"], "tts": "kokoro", "stt": "small"}
    data["voice"] = {**data["voice"], "input_device": "USB Mic, ALSA", "sensitivity": 0.8}
    turbo = voice_config(Settings.model_validate(data), paths)
    assert (turbo.tts_engine, turbo.stt_device, turbo.stt_compute) == ("kokoro", "auto", "float16")
    assert (turbo.input_device, turbo.sensitivity) == ("USB Mic, ALSA", 0.8)


def test_unavailable_without_the_extra(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    import importlib.util

    from santro.bus import EventBus

    real = importlib.util.find_spec
    monkeypatch.setattr(
        importlib.util, "find_spec", lambda name, *a: None if name == "zmq" else real(name, *a)
    )
    assert voice_extra_missing() is not None
    bridge = VoiceBridge(EventBus(), paths=get_paths(tmp_path))
    status = bridge.status
    assert (status.available, status.running, status.state) == (False, False, "disabled")
    assert status.reason and "--extra voice" in status.reason


async def test_models_are_checked_before_spawning(
    open_core: Callable[..., Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    import time

    import voice.models

    async with open_core(FakeLLM(), None) as api:  # the real command, no models in SANTRO_HOME
        started = time.monotonic()
        response = await api.post("/voice/start")
        assert response.status_code == 503 and time.monotonic() - started < 5, "no process"
        message = response.json()["error"]["message"]
        assert "Voice models missing" in message and "whisper-base" in message
        bridge = api.server.app.state.services.voice
        assert bridge._process is None and bridge.status.available is False

        # After `python -m voice setup` the next start tries again (no restart of Santro).
        monkeypatch.setattr(voice.models, "missing", lambda _config: [])
        launched: list[bool] = []

        async def fake_launch() -> None:
            launched.append(True)
            raise SantroError("unavailable", "engines failed to load")

        monkeypatch.setattr(bridge, "_launch", fake_launch)
        again = await api.post("/voice/start")
        assert again.status_code == 503 and launched == [True]


async def test_a_crash_looping_voice_process_is_given_up_on(
    open_core: Callable[..., Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each restart that comes back up must not refill the restart budget (P10 fix)."""
    import asyncio
    import time

    import santro.voice_bridge.client as client

    monkeypatch.setattr(client, "RESTART_BACKOFF_S", (0.05, 0.05))

    async def until(condition: Callable[[], object], timeout: float = 60) -> None:
        deadline = time.monotonic() + timeout
        while not condition():
            assert time.monotonic() < deadline, "timed out"
            await asyncio.sleep(0.05)

    async with open_core(FakeLLM(), voice_command(wavs=())) as api:
        assert (await api.post("/voice/start")).status_code == 200
        bridge = api.server.app.state.services.voice
        killed: list[int] = []
        for _ in range(3):  # the first process and its two restarts
            await until(
                lambda: (
                    bridge._process is not None
                    and bridge._process.pid not in killed
                    and bridge.status.running
                )
            )
            killed.append(bridge._process.pid)
            bridge._process.kill()
        await until(lambda: "keeps exiting" in (bridge.status.reason or ""))
        await asyncio.sleep(0.3)
        assert bridge._process is None and not bridge.status.running
        # Starting it again by hand gives it a fresh budget.
        assert (await api.post("/voice/start")).status_code == 200
        assert bridge._restarts == 0


class RepoArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    repo: str


def ci_tools(called: list[str]) -> LocalTools:
    """Stand-ins with the github server's names and tiers (no network in tests)."""

    async def status(args: BaseModel) -> ToolResult:
        called.append("ci_status")
        return ToolResult(
            content='[{"id": 9, "name": "ci", "branch": "main", "conclusion": "failure"}]',
            summary="1 run: ci failed on main",
        )

    async def logs(args: BaseModel) -> ToolResult:
        called.append("ci_logs")
        return ToolResult(content="FAILED tests/test_auth.py::test_login - 401 != 200")

    tools = LocalTools()
    tools.register(
        "github.ci_status", description="CI runs.", tier="read", model=RepoArgs, fn=status
    )
    tools.register(
        "github.ci_logs",
        description="Failed job logs.",
        tier="read",
        model=RepoArgs,
        fn=logs,
        untrusted_output=True,
    )
    return tools


async def test_full_flow_what_failed_in_my_last_ci_run(open_core: Callable[..., Any]) -> None:
    """P11's target flow, offline: wake word → STT → agent with two GitHub tools → spoken
    answer, with every action visible to the app (events + /actions)."""
    called: list[str] = []
    fake = FakeLLM()
    fake.push(
        FakeTurn(tool_calls=[("github__ci_status", {"repo": "acme/app"})]),
        FakeTurn(tool_calls=[("github__ci_logs", {"repo": "acme/app"})]),
        FakeTurn(text="The ci run on main failed: test_login got a 401 instead of 200."),
    )
    command = voice_command("what failed in my last ci run", wavs=("wake_then_command",))
    async with open_core(fake, command, tools=ci_tools(called)) as api, api.events() as stream:
        assert (await api.post("/voice/start")).status_code == 200
        final = data(await stream.wait_type("stt.final", timeout=30))
        assert final["text"] == "what failed in my last ci run"
        run = data(await stream.wait_type("run.started", timeout=10))
        assert run["channel"] == "voice"
        await stream.run_finished(run["run_id"], timeout=30)
        await wait_state(stream, "speaking")
        await wait_state(stream, "idle")
        events = stream.for_run(run["run_id"])
        finished = [data(e)["action"] for e in events if e.type == "tool.finished"]
        assert [(a["tool"], a["status"]) for a in finished] == [
            ("github.ci_status", "succeeded"),
            ("github.ci_logs", "succeeded"),
        ]
        done = next(data(e)["message"] for e in events if e.type == "assistant.done")
        assert "test_login" in done["content"]
        actions = (await api.get("/actions", params={"run_id": run["run_id"]})).json()["items"]
        assert {a["tool"] for a in actions} == {"github.ci_status", "github.ci_logs"}
    assert called == ["ci_status", "ci_logs"]
