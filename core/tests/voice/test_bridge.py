"""The core ↔ voice bridge: a real core spawns a real ``python -m voice --fake`` process and they
talk over ZeroMQ on 127.0.0.1. Fake engines replay WAV fixtures and scripted transcripts."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import subprocess
import sys
import threading
import time
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import numpy as np
import pytest
from pydantic import BaseModel, ConfigDict

from santro.api.errors import SantroError
from santro.api.schemas import Approval, Settings
from santro.api.schemas.events import ApprovalEventData, RunFinishedData
from santro.app import CoreOptions, create_app
from santro.brain.fake_llm import FakeLLM, FakeTurn
from santro.brain.llm import unreachable_error
from santro.bus import EventBus
from santro.bus.events import (
    ApprovalRequestedEvent,
    ApprovalResolvedEvent,
    AssistantTokenData,
    AssistantTokenEvent,
    RunFinishedEvent,
)
from santro.config.paths import get_paths
from santro.config.settings import SettingsStore
from santro.tools.local import LocalTools
from santro.tools.types import ToolResult
from santro.voice_bridge.client import VoiceBridge, voice_extra_missing
from santro.voice_bridge.config import voice_config
from tests.contract.harness import ContractClient, EventStream, serve
from tests.voice.conftest import fixture
from voice.audio import write_wav
from voice.ipc import TOKEN_ENV, ErrorEvent, SpokenEvent


def voice_command(*transcripts: str, wavs: tuple[str | Path, ...] = ("command",)) -> list[str]:
    argv = [sys.executable, "-m", "voice", "--fake", "--speed", "2"]
    for wav in wavs:
        argv += ["--input-wav", str(fixture(wav) if isinstance(wav, str) else wav)]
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


async def test_write_approval_by_voice(open_core: Callable[..., Any], tmp_path: Path) -> None:
    pause = tmp_path / "pause.wav"  # 4 s at double speed: long enough to hear the question
    write_wav(pause, np.zeros(16_000 * 8, dtype=np.int16))
    written: list[str] = []
    fake = FakeLLM()
    fake.push(
        FakeTurn(tool_calls=[("notes__save", {"text": "buy milk"})]),
        FakeTurn(text="Saved."),
    )
    command = voice_command("note to buy milk", "yes please", wavs=("command", pause, "command"))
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

        monkeypatch.setattr(bridge, "_spawn_process", fake_launch)
        again = await api.post("/voice/start")
        assert again.status_code == 503 and launched == [True]


async def test_a_crash_looping_voice_process_is_given_up_on(
    open_core: Callable[..., Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each restart that comes back up must not refill the restart budget (P10 fix)."""
    import santro.voice_bridge.client as client

    monkeypatch.setattr(client, "RESTART_BACKOFF_S", (0.05, 0.05))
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


# ----------------------------------------------------------------------------- approvals by voice


class SpokenApprovals:
    """A bridge without a voice process: records what is said, and plays the user's side."""

    def __init__(self) -> None:
        self.bridge = VoiceBridge(EventBus(), reason="no voice process in this test")
        self.bridge._status = self.bridge.status.model_copy(update={"running": True})
        self.bridge._command_reply = self._command  # type: ignore[method-assign]
        self.bridge.attach(runs=self, sessions=self, approvals=self)  # type: ignore[arg-type]
        self.commands: list[tuple[str, dict[str, Any]]] = []
        self.decided: list[tuple[str, bool]] = []
        self.requests: list[str] = []

    async def _command(self, name: str, **fields: Any) -> dict[str, Any]:
        self.commands.append((name, fields))
        return {"ok": True}

    # what the bridge uses of the run, session and approval services
    async def submit(self, _session: str, text: str, channel: str) -> tuple[Any, str]:
        self.requests.append(text)
        return SimpleNamespace(id=f"msg_{len(self.requests)}"), f"run_{len(self.requests)}"

    async def find_or_create(self, *_args: str) -> Any:
        return SimpleNamespace(id="ses_1")

    async def add_message(self, *_args: str, **_fields: Any) -> Any:
        return SimpleNamespace(id="msg_answer")

    async def decide(self, approval_id: str, *, approve: bool, channel: str) -> None:
        assert channel == "voice"
        self.decided.append((approval_id, approve))

    def said(self) -> str:
        """Everything spoken since the last call."""
        texts = [f["text"] for name, f in self.commands if name == "speak"]
        self.commands.clear()
        return " ".join(texts)

    async def ask(self, number: int, text: str) -> None:
        self.bridge._voice_runs.add(f"run_{number}")
        await self.bridge._on_bus_event(
            ApprovalRequestedEvent(data=ApprovalEventData(approval=self.approval(number, text)))
        )

    @staticmethod
    def approval(number: int, text: str, status: str = "pending") -> Approval:
        now = datetime.now(UTC)
        return Approval.model_validate(
            {
                "id": f"apr_{number}",
                "run_id": f"run_{number}",
                "session_id": "ses_1",
                "action_id": f"act_{number}",
                "tool": "notes.save",
                "args": {"text": text},
                "tier": "write",
                "untrusted_origin": False,
                "reason": "r",
                "preview": None,
                "voice_allowed": True,
                "status": status,
                "created_at": now,
                "expires_at": now + timedelta(minutes=5),
                "resolved_by": None,
            }
        )

    async def finish_question(self, *, interrupted: bool = False) -> None:
        """The voice process has played the question (or it was cut off)."""
        listen = [f for name, f in self.commands if name == "speak" and f.get("listen")]
        assert len(listen) == 1 and listen[0]["final"], "one question, listening at its end"
        await self.bridge._on_voice_event(
            SpokenEvent(reply_id=listen[0]["reply_id"], interrupted=interrupted)
        )

    async def hear(self, text: str) -> None:
        await self.bridge._on_utterance("utt_1", text)

    async def finish_run(self, number: int, **fields: Any) -> None:
        run = {"status": "succeeded", "error": None, "duration_ms": 1, **fields}
        await self.bridge._on_bus_event(
            RunFinishedEvent(data=RunFinishedData(run_id=f"run_{number}", **run))
        )


async def test_one_approval_is_asked_at_a_time() -> None:
    talk = SpokenApprovals()
    await talk.ask(1, "buy milk")
    await talk.ask(2, "call the bank")
    await talk.finish_question()
    said = talk.said()
    assert "buy milk" in said and "bank" not in said
    await talk.hear("yes")
    assert talk.decided == [("apr_1", True)], "a yes answers only the question that was asked"
    await talk.finish_question()
    assert "call the bank" in talk.said()
    await talk.hear("no")
    assert talk.decided == [("apr_1", True), ("apr_2", False)] and talk.requests == []


async def test_a_yes_before_the_question_was_heard_approves_nothing() -> None:
    talk = SpokenApprovals()
    await talk.ask(1, "buy milk")
    await talk.hear("yes")
    assert talk.decided == []


async def test_a_yes_to_a_question_that_was_cut_off_hears_it_again() -> None:
    talk = SpokenApprovals()
    await talk.ask(1, "buy milk")
    await talk.finish_question(interrupted=True)
    talk.commands.clear()
    await talk.hear("yes")
    assert talk.decided == []
    await talk.finish_question()
    assert "buy milk" in talk.said()
    await talk.hear("yes")
    assert talk.decided == [("apr_1", True)]


async def test_a_no_to_a_question_that_was_cut_off_counts() -> None:
    talk = SpokenApprovals()
    await talk.ask(1, "buy milk")
    await talk.finish_question(interrupted=True)
    await talk.hear("stop")
    assert talk.decided == [("apr_1", False)]


async def test_unclear_answers_are_asked_again_then_left_to_the_app() -> None:
    talk = SpokenApprovals()
    await talk.ask(1, "buy milk")
    for _ in range(2):
        await talk.finish_question()
        talk.commands.clear()
        await talk.hear("yes or no")
    await talk.finish_question()
    assert "didn't get that" in talk.said()
    await talk.hear("hmm")
    assert "in the app" in talk.said()
    await talk.hear("yes")
    assert talk.decided == []


async def test_a_request_instead_of_an_answer_comes_first() -> None:
    talk = SpokenApprovals()
    await talk.ask(7, "buy milk")
    await talk.finish_question()
    talk.commands.clear()
    await talk.hear("what is the weather in chennai")
    assert talk.requests == ["what is the weather in chennai"] and talk.said() == ""
    await talk.hear("yes")
    assert talk.decided == [], "that yes answers whatever the new reply asked"
    await talk.finish_run(1)
    await talk.finish_question()
    assert "buy milk" in talk.said()
    await talk.hear("yes")
    assert talk.decided == [("apr_7", True)]


async def test_an_approval_settled_in_the_app_is_not_answered_by_voice() -> None:
    talk = SpokenApprovals()
    await talk.ask(1, "buy milk")
    await talk.finish_question()
    await talk.bridge._on_bus_event(
        ApprovalResolvedEvent(
            data=ApprovalEventData(approval=talk.approval(1, "buy milk", "denied"))
        )
    )
    await talk.hear("yes")
    assert talk.decided == []


async def test_a_failed_run_says_why() -> None:
    talk = SpokenApprovals()
    await talk.hear("what is the weather in chennai")
    error = unreachable_error("http://127.0.0.1:11434").to_api()
    await talk.finish_run(1, status="failed", error=error)
    assert talk.said() == "My AI model isn't running. Start Ollama, then ask me again."


# ----------------------------------------------------------------------------- staying up


async def test_a_flood_of_events_does_not_end_speech(tmp_path: Path) -> None:
    talk = SpokenApprovals()
    current = SettingsStore(get_paths(tmp_path)).load()
    applied: list[Settings] = []

    async def apply(settings: Settings) -> None:
        applied.append(settings)

    talk.bridge._settings = lambda: current
    talk.bridge._on_settings = apply  # type: ignore[method-assign]
    follower = asyncio.create_task(talk.bridge._follow_bus())
    try:
        await asyncio.sleep(0)
        [subscription] = talk.bridge._bus._subscribers
        subscription._maxsize = 1
        await talk.hear("tell me a story")
        done = RunFinishedEvent(
            data=RunFinishedData(run_id="run_9", status="succeeded", error=None, duration_ms=1)
        )
        for _ in range(3):
            talk.bridge._bus.publish(done)
        assert subscription.overflowed
        for _ in range(100):
            if not subscription.overflowed:
                break
            await asyncio.sleep(0.01)
        assert applied == [current], "a settings change may have been among the lost events"
        talk.commands.clear()
        await talk.hear("tell me a joke")
        talk.bridge._bus.publish(
            AssistantTokenEvent(
                data=AssistantTokenData(run_id="run_2", message_id="m", delta="Knock knock. ")
            )
        )
        for _ in range(100):
            if talk.commands:
                break
            await asyncio.sleep(0.01)
        assert talk.said() == "Knock knock."
    finally:
        follower.cancel()


CRASHES = """
import os, sys
from pathlib import Path
from voice.__main__ import main
from voice.server import VoiceServer

log, crashing = Path(sys.argv[1]), sys.argv[2].split(",")
with log.open("a") as out:
    out.write(f"{os.getpid()}\\n")
if str(len(log.read_text().split())) in crashing:
    async def crash(*_args):
        os._exit(9)
    VoiceServer._configure = crash
sys.argv = ["voice", *sys.argv[3:]]
raise SystemExit(main())
"""


def crashing_voice(log: Path, *crashing: int) -> list[str]:
    """A fake voice process whose nth launches (from 1) die while loading their models."""
    which = ",".join(map(str, crashing)) or "none"
    return [sys.executable, "-c", CRASHES, str(log), which, *voice_command(wavs=())[3:]]


async def until(condition: Callable[[], object], timeout: float = 60) -> None:
    deadline = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < deadline, "timed out"
        await asyncio.sleep(0.02)


@pytest.fixture
def fast_restarts(monkeypatch: pytest.MonkeyPatch) -> None:
    import santro.voice_bridge.client as client

    monkeypatch.setattr(client, "RESTART_BACKOFF_S", (0.05, 0.05, 0.05))


def hear_problems(bridge: Any) -> list[str]:
    told: list[str] = []

    async def tell(problem: str) -> None:
        told.append(problem)

    bridge._tell = tell
    return told


@pytest.mark.usefixtures("fast_restarts")
async def test_a_restart_that_crashes_while_loading_is_tried_again(
    open_core: Callable[..., Any], tmp_path: Path
) -> None:
    launches = tmp_path / "launches"
    async with open_core(FakeLLM(), crashing_voice(launches, 2, 3)) as api:
        assert (await api.post("/voice/start")).status_code == 200
        bridge = api.server.app.state.services.voice
        told = hear_problems(bridge)
        first = bridge._process.pid
        bridge._process.kill()
        await until(
            lambda: bridge.status.running and bridge._process and bridge._process.pid != first
        )
        await asyncio.sleep(1)  # time for a second restart loop to show itself
        pids = launches.read_text().split()
        assert len(pids) == 4
        assert bridge.status.running and bridge.status.reason is None
        assert told == []


@pytest.mark.usefixtures("fast_restarts")
async def test_a_voice_process_that_does_not_come_back_is_reported(
    open_core: Callable[..., Any], tmp_path: Path
) -> None:
    launches = tmp_path / "launches"
    async with open_core(FakeLLM(), crashing_voice(launches, 2, 3, 4)) as api:
        assert (await api.post("/voice/start")).status_code == 200
        bridge = api.server.app.state.services.voice
        told = hear_problems(bridge)
        bridge._process.kill()
        await until(lambda: told)
        await asyncio.sleep(0.5)
        assert len(launches.read_text().split()) == 4, "it keeps trying within its budget"
        assert bridge._process is None and not bridge.status.running
        assert "stopped while starting (code 9)" in (bridge.status.reason or "")
        [message] = told
        assert "Voice is off until you start it again" in message

        assert (await api.post("/voice/start")).status_code == 200  # by hand it works again


@pytest.mark.parametrize("how", ["stop", "settings"])
async def test_voice_turned_off_while_it_waits_to_restart_stays_off(
    open_core: Callable[..., Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    import santro.voice_bridge.client as client

    monkeypatch.setattr(client, "RESTART_BACKOFF_S", (1.5,))
    launches = tmp_path / "launches"
    async with open_core(FakeLLM(), crashing_voice(launches)) as api:
        assert (await api.post("/voice/start")).status_code == 200
        bridge = api.server.app.state.services.voice
        told = hear_problems(bridge)
        bridge._process.kill()
        await until(lambda: not bridge.status.running)
        if how == "stop":
            assert (await api.post("/voice/stop")).status_code == 200
        else:
            off = await api.patch("/settings", json={"voice": {"enabled": False}})
            assert off.status_code == 200
        await asyncio.sleep(2)
        assert len(launches.read_text().split()) == 1 and told == []
        assert bridge._process is None and not bridge.status.running


async def test_stop_wins_over_a_start_in_progress(
    open_core: Callable[..., Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    entered, go = threading.Event(), threading.Event()

    async def slow_check() -> None:
        entered.set()
        await asyncio.to_thread(go.wait, 30)

    async with open_core(FakeLLM(), crashing_voice(tmp_path / "launches")) as api:
        bridge = api.server.app.state.services.voice
        monkeypatch.setattr(bridge, "_check_models", slow_check)
        starting = asyncio.create_task(api.post("/voice/start"))
        assert await asyncio.to_thread(entered.wait, 30)
        assert (await api.post("/voice/stop")).json()["running"] is False
        go.set()
        response = await starting
        assert response.status_code == 409 and "stopped" in response.json()["error"]["message"]
        assert bridge._process is None and not bridge.status.running


@pytest.mark.usefixtures("fast_restarts")
async def test_voice_that_crashes_at_startup_is_tried_again(
    open_core: Callable[..., Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SANTRO_VOICE_AUTOSTART", "1")
    launches = tmp_path / "launches"
    async with open_core(FakeLLM(), crashing_voice(launches, 1)) as api:
        bridge = api.server.app.state.services.voice
        await until(lambda: bridge.status.running)
        assert (await api.get("/notifications")).json()["items"] == []
        assert len(launches.read_text().split()) == 2


async def test_a_voice_problem_is_shown_in_the_app(open_core: Callable[..., Any]) -> None:
    async with open_core(FakeLLM(), voice_command()) as api:
        bridge = api.server.app.state.services.voice
        for _ in range(2):  # the same problem twice in a row is one notification
            await bridge._on_voice_event(ErrorEvent(message="The microphone stopped working"))
        items = (await api.get("/notifications")).json()["items"]
    assert [(n["kind"], n["title"], n["body"]) for n in items] == [
        ("system", "Voice", "The microphone stopped working")
    ]
