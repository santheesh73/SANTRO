"""``santro`` CLI commands against the mock server, with snapshots of what they print.

Regenerate the snapshots after an intended change: ``SANTRO_UPDATE_SNAPSHOTS=1 uv run pytest
tests/interfaces/test_cli.py``.
"""

from __future__ import annotations

import os
import re
import threading
import time
from collections.abc import Iterator
from pathlib import Path

import pytest
from typer.testing import CliRunner

from santro.__main__ import build_app
from santro.api.schemas import CONTRACT_VERSION
from tests.contract.conftest import make_core_app
from tests.contract.harness import LiveServer, serve
from tests.interfaces.conftest import sync_rest

SNAPSHOTS = Path(__file__).with_name("snapshots")
IDS = re.compile(r"\b(ses|run|msg|apr|act|ntf|utt)_[A-Za-z0-9]+")


def invoke(*args: str, input: str | None = None) -> tuple[int, str]:
    runner = CliRunner()
    result = runner.invoke(build_app(), list(args), input=input, env={"COLUMNS": "100"})
    return result.exit_code, result.output


def normalize(text: str) -> str:
    text = IDS.sub(lambda m: f"{m.group(1)}_…", text)
    return "\n".join(line.rstrip() for line in text.rstrip().splitlines()) + "\n"


def snapshot(name: str, text: str) -> None:
    path = SNAPSHOTS / f"{name}.txt"
    actual = normalize(text)
    if os.environ.get("SANTRO_UPDATE_SNAPSHOTS") == "1" or not path.exists():
        path.write_text(actual, encoding="utf-8")
    assert actual == path.read_text(encoding="utf-8"), f"snapshot {name} changed"


def decide_when_pending(mock: LiveServer, decision: str, channel: str = "app") -> threading.Thread:
    """Decide the next pending approval from another client (like the app would)."""

    def work() -> None:
        with sync_rest(mock) as http:
            for _ in range(200):
                items = http.get("/approvals", params={"status": "pending"}).json()["items"]
                if items:
                    http.post(
                        f"/approvals/{items[0]['id']}",
                        json={"decision": decision, "channel": channel},
                    )
                    return
                time.sleep(0.05)

    thread = threading.Thread(target=work, daemon=True)
    thread.start()
    return thread


def test_help_lists_every_command() -> None:
    code, out = invoke("--help")
    assert code == 0
    for command in (
        "chat", "ask", "sessions", "approvals", "kill", "voice", "brief", "status", "mode",
        "serve", "init", "paths", "doctor", "auth", "telegram",
    ):  # fmt: skip
        assert re.search(rf"^\s+{command}\s", out, re.MULTILINE), command
    code, out = invoke("auth", "--help")
    assert code == 0 and "telegram" in out and "google" in out


def test_status(mock: LiveServer) -> None:
    code, out = invoke("status")
    assert code == 0
    assert f"contract {CONTRACT_VERSION}" in out
    snapshot("status", re.sub(r"\d+\.\d+\.\d+\S*", "x.y.z", out))


def test_mode_commands(mock: LiveServer) -> None:
    code, out = invoke("mode")
    assert code == 0 and out.startswith("Normal mode:")
    code, out = invoke("mode", "list")
    assert code == 0
    snapshot("mode_list", out)
    code, out = invoke("mode", "set", "Work")
    assert code == 0 and "Switched to Work mode." in out
    with sync_rest(mock) as http:
        assert http.get("/health").json()["active_mode"] == "work"
    code, out = invoke("mode", "preview", "monster", "--text", "Hello.")
    assert code == 0 and "Speaking: Hello." in out
    code, out = invoke("mode", "set", "pirate")
    assert code != 0 and "pirate" in out.lower()


def test_sessions(mock: LiveServer) -> None:
    code, out = invoke("sessions", "--limit", "3")
    assert code == 0
    snapshot("sessions", out)


def test_ask_streams_the_reply(mock: LiveServer) -> None:
    code, out = invoke("ask", "what's the weather like")
    assert code == 0
    lines = out.splitlines()
    assert any(line.startswith("· ") for line in lines), "steps are shown"
    with sync_rest(mock) as http:
        session = http.get("/sessions").json()["items"][0]
        messages = http.get(f"/sessions/{session['id']}/messages").json()["items"]
    assert session["channel"] == "cli"
    assert messages[-1]["content"].strip() in out, "the streamed reply is the final message"
    code, quiet = invoke("ask", "-q", "what's the weather like")
    assert code == 0 and not any(line.startswith("· ") for line in quiet.splitlines())


def test_ask_failure_exits_1(mock: LiveServer) -> None:
    code, out = invoke("ask", "please fail")
    assert code == 1
    assert "Failed:" in out


def test_chat_approves_a_write_inline(mock: LiveServer) -> None:
    code, out = invoke("chat", "--new", input="approve filing an issue\ny\n/exit\n")
    assert code == 0, out
    assert "Approval needed (write) github.create_issue" in out
    assert "Approve? [y/N]" in out and "approved" in out
    with sync_rest(mock) as http:
        resolved = http.get("/approvals").json()["items"][0]
    assert resolved["resolved_by"] == "cli"


def test_chat_points_dangerous_approvals_to_the_app(mock: LiveServer) -> None:
    decider = decide_when_pending(mock, "deny")
    code, out = invoke("chat", "--new", input="approve a dangerous shell command\n/exit\n")
    decider.join(5)
    assert code == 0, out
    assert "Approval needed (dangerous) shell.run" in out
    assert "can only be approved in the Santro app" in out
    assert "Approve? [y/N]" not in out


def test_chat_new_and_exit(mock: LiveServer) -> None:
    code, out = invoke("chat", input="/new\n/exit\n")
    assert code == 0
    assert out.count("ses_") >= 2 and "New conversation" in out


def test_approvals_list_and_decide(mock: LiveServer) -> None:
    code, out = invoke("approvals")
    assert code == 0 and "Nothing is waiting for approval." in out

    with sync_rest(mock) as http:
        session = http.post("/sessions", json={"title": "t", "channel": "app"}).json()
        http.post(
            f"/sessions/{session['id']}/messages", json={"content": "approve a dangerous run"}
        )
        for _ in range(100):
            pending = http.get("/approvals", params={"status": "pending"}).json()["items"]
            if pending:
                break
            time.sleep(0.05)
    approval_id = pending[0]["id"]

    code, out = invoke("approvals")
    assert code == 0
    snapshot("approvals_dangerous", out)

    code, out = invoke("approvals", "approve", approval_id)
    assert code == 1 and "can only be approved in the Santro app" in out
    code, out = invoke("approvals", "deny", approval_id, "--note", "not now")
    assert code == 0 and out.startswith("Denied: shell.run")
    code, out = invoke("approvals", "deny", approval_id)
    assert code == 1 and "already denied" in out


def test_kill_voice_and_brief(mock: LiveServer) -> None:
    code, out = invoke("kill")
    assert code == 0 and out.startswith("Stopped 0 run(s) and 0 action(s)")
    assert invoke("voice", "mute") == (0, "Voice: muted\n")
    assert invoke("voice", "unmute") == (0, "Voice: idle\n")
    assert invoke("voice", "stop") == (0, "Voice: off\n")
    code, out = invoke("voice", "louder")
    assert code == 2
    code, out = invoke("brief", "morning")
    assert code == 0 and out.strip(), "the brief's text is printed"


def test_offline_and_bad_url(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SANTRO_TOKEN", "x")
    monkeypatch.setenv("SANTRO_CORE_URL", "http://127.0.0.1:9")
    code, out = invoke("status")
    assert code == 3 and "Can't reach Santro Core" in out
    monkeypatch.setenv("SANTRO_CORE_URL", "http://example.com:7777")
    code, out = invoke("status")
    assert code == 1 and "must be a loopback address" in out


def test_missing_token(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SANTRO_TOKEN", raising=False)
    monkeypatch.setenv("SANTRO_HOME", str(tmp_path))
    code, out = invoke("status")
    assert code == 1 and "santro init" in out


# ----------------------------------------------------------------------------- the real core


@pytest.fixture
def real_core(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """The real core (scripted brain, no model) for the commands that matter most."""
    with serve(make_core_app(tmp_path)) as server:
        monkeypatch.setenv("SANTRO_CORE_URL", f"http://127.0.0.1:{server.port}")
        monkeypatch.delenv("SANTRO_TOKEN", raising=False)
        monkeypatch.setenv("SANTRO_HOME", str(tmp_path))  # the token comes from auth_token
        yield tmp_path


def test_against_the_real_core(real_core: Path) -> None:
    code, out = invoke("status")
    assert code == 0 and f"contract {CONTRACT_VERSION}" in out
    code, out = invoke("ask", "find my notes about the trip")
    assert code == 0 and "· notes.list…" in out
    code, out = invoke("sessions")
    assert code == 0 and "cli" in out
    code, out = invoke("approvals")
    assert code == 0 and "Nothing is waiting for approval." in out
    code, out = invoke("kill")  # (the in-process core logs to the same captured stdout)
    assert code == 0 and "Stopped 0 run(s)" in out
