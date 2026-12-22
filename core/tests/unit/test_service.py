"""``santro service`` / ``santro start``: autostart files and the background start."""

from __future__ import annotations

import sys
import threading
import time
import tomllib
from pathlib import Path
from typing import Any, ClassVar

import httpx
import pytest
import respx
from typer.testing import CliRunner

from santro import service
from santro.__main__ import _serve, build_app

CMD = ["/venv/bin/python", "-m", "santro", "serve"]


def test_windows_entry_is_a_hidden_script_in_the_startup_folder(tmp_path: Path) -> None:
    command = service.launch_command("windows", Path("C:/venv/Scripts/python.exe"))
    assert command[0].endswith("pythonw.exe")
    item = service.entry("windows", command, tmp_path)
    assert item.path == (
        tmp_path / "AppData/Roaming/Microsoft/Windows/Start Menu/Programs/Startup/Santro.vbs"
    )
    assert item.text.startswith('CreateObject("WScript.Shell").Run "')
    assert item.text.rstrip().endswith(", 0, False")  # 0 = hidden window, do not wait
    assert '""-m"" ""santro"" ""serve""' in item.text


def test_macos_entry_is_a_launch_agent(tmp_path: Path) -> None:
    item = service.entry("macos", ["/a b/python", "-m", "santro", "serve"], tmp_path)
    assert item.path == tmp_path / "Library/LaunchAgents/dev.santro.core.plist"
    assert "<key>RunAtLoad</key>" in item.text and "<string>/a b/python</string>" in item.text


def test_linux_entry_is_an_autostart_desktop_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    item = service.entry("linux", ["/a b/python", "-m", "santro", "serve"], tmp_path)
    assert item.path == tmp_path / ".config/autostart/santro.desktop"
    assert 'Exec="/a b/python" -m santro serve' in item.text


def test_install_status_uninstall_round_trip(tmp_path: Path) -> None:
    item = service.entry("linux", CMD, tmp_path / "home")
    assert not service.installed(item)
    assert service.install(item) == item.path
    assert service.installed(item)
    assert service.uninstall(item) is True
    assert service.uninstall(item) is False


def test_windows_script_keeps_its_crlf(tmp_path: Path) -> None:
    item = service.entry("windows", CMD, tmp_path)
    service.install(item)
    assert item.path.read_bytes().endswith(b"False\r\n")


HEALTH = "http://127.0.0.1:7777/api/v1/health"


@respx.mock
def test_only_santro_counts_as_running() -> None:
    route = respx.get(HEALTH)
    route.respond(json={"status": "ok", "contract_version": "1.0.0"})
    assert service.is_running(7777)
    route.respond(404, text="another web server")
    assert not service.is_running(7777)
    route.respond(json=["another", "program"])
    assert not service.is_running(7777)
    route.mock(side_effect=httpx.ConnectError("refused"))
    assert not service.is_running(7777)


def test_a_program_that_never_answers_is_not_santro() -> None:
    with service.claim_port(0) as other:
        assert not service.is_running(other.getsockname()[1], timeout=0.2)


def test_a_core_that_is_still_starting_counts() -> None:
    with service.claim_port(0) as core:
        port = core.getsockname()[1]

        def answer_late() -> None:
            time.sleep(0.3)
            connection, _ = core.accept()
            with connection:
                connection.recv(4096)
                body = b'{"contract_version": "1.0.0"}'
                connection.sendall(
                    b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\n\r\n%s" % (len(body), body)
                )

        thread = threading.Thread(target=answer_late, daemon=True)
        thread.start()
        assert service.is_running(port, timeout=10)
        thread.join(5)


def test_the_port_belongs_to_one_core() -> None:
    with service.claim_port(0) as first:
        port = first.getsockname()[1]
        assert first.getsockname()[0] == "127.0.0.1"
        assert service.port_taken(port)
        with pytest.raises(OSError):
            service.claim_port(port)
    assert not service.port_taken(port)


@pytest.mark.parametrize(
    ("santro_answers", "message"),
    [(True, "Santro is already running"), (False, "another program uses")],
)
def test_a_second_core_opens_nothing(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    santro_answers: bool,
    message: str,
) -> None:
    monkeypatch.setattr(
        "santro.app.create_app", lambda: pytest.fail("the second core must not start up")
    )
    monkeypatch.setattr(service, "is_running", lambda port, **_k: santro_answers)
    with service.claim_port(0) as first:
        assert _serve(first.getsockname()[1]) == 1
    assert message in capsys.readouterr().err


class Spawned:
    """Stands in for ``subprocess.Popen``."""

    commands: ClassVar[list[list[str]]] = []
    exit_code: ClassVar[int | None] = None

    def __init__(self, command: list[str], **_options: Any) -> None:
        Spawned.commands.append(command)

    def poll(self) -> int | None:
        return Spawned.exit_code


@pytest.fixture
def spawned(monkeypatch: pytest.MonkeyPatch) -> type[Spawned]:
    monkeypatch.setattr(service.subprocess, "Popen", Spawned)
    monkeypatch.setattr(Spawned, "commands", [])
    monkeypatch.setattr(Spawned, "exit_code", None)
    monkeypatch.setattr(service.time, "sleep", lambda _s: None)
    return Spawned


def test_start_waits_until_santro_answers(
    spawned: type[Spawned], monkeypatch: pytest.MonkeyPatch
) -> None:
    answers = iter([False, False, True])
    monkeypatch.setattr(service, "is_running", lambda port: next(answers))
    assert service.start_detached(CMD, 7777)
    assert spawned.commands == [CMD]


def test_start_gives_up_in_time_or_when_the_core_exits(
    spawned: type[Spawned], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(service, "is_running", lambda port: False)
    assert service.start_detached(CMD, 7777, wait_s=0.0) is False
    monkeypatch.setattr(spawned, "exit_code", 3)
    assert service.start_detached(CMD, 7777, wait_s=3600) is False


@pytest.mark.parametrize(
    ("running", "taken", "starts", "code", "message"),
    [
        (True, True, False, 0, "already running"),
        (False, True, False, 1, "another program uses"),
        (False, False, True, 0, "Santro is running on"),
        (False, False, False, 1, "did not start"),
    ],
)
def test_start_always_says_what_happened(
    monkeypatch: pytest.MonkeyPatch,
    running: bool,
    taken: bool,
    starts: bool,
    code: int,
    message: str,
) -> None:
    calls: list[int] = []

    def start(_command: list[str], port: int) -> bool:
        calls.append(port)
        return starts

    monkeypatch.setattr(service, "is_running", lambda port, **_k: running)
    monkeypatch.setattr(service, "port_taken", lambda port: taken)
    monkeypatch.setattr(service, "start_detached", start)
    result = CliRunner().invoke(build_app(), ["start"])
    assert result.exit_code == code
    assert message in result.output
    assert bool(calls) is not taken


@pytest.mark.parametrize(
    ("account", "name"),
    [("priya", "Priya"), ("SANTHEESH", "Santheesh"), ("McKay", "McKay"), ("root", "friend")],
)
def test_init_greets_the_owner_of_the_pc(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, account: str, name: str
) -> None:
    monkeypatch.setenv("SANTRO_HOME", str(tmp_path))
    monkeypatch.setattr("getpass.getuser", lambda: account)
    assert CliRunner().invoke(build_app(), ["init"]).exit_code == 0
    assert tomllib.loads((tmp_path / "santro.toml").read_text("utf-8"))["user"]["name"] == name


def test_cli_install_status_uninstall(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(Path, "home", staticmethod(lambda: tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setattr(service, "current_platform", lambda: "linux")
    runner = CliRunner()
    assert "will start at login" in runner.invoke(build_app(), ["service", "install"]).output
    assert "Starts at login : yes" in runner.invoke(build_app(), ["service", "status"]).output
    assert "Removed" in runner.invoke(build_app(), ["service", "uninstall"]).output
    assert "not set" in runner.invoke(build_app(), ["service", "uninstall"]).output


def test_launch_command_uses_this_interpreter() -> None:
    assert service.launch_command("linux")[:1] == [sys.executable]
