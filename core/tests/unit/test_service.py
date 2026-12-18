"""``santro service`` / ``santro start``: autostart files and the background start."""

from __future__ import annotations

import socket
import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

from santro import service
from santro.__main__ import build_app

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


def test_is_running_sees_a_listener() -> None:
    with socket.socket() as srv:
        srv.bind(("127.0.0.1", 0))
        srv.listen()
        port = srv.getsockname()[1]
        assert service.is_running(port)
    assert not service.is_running(port)


def test_start_does_nothing_when_the_core_already_runs(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(service, "is_running", lambda port: True)
    monkeypatch.setattr(
        service.subprocess, "Popen", lambda *a, **k: pytest.fail("must not spawn a second core")
    )
    assert service.start_detached(CMD, 7777)


def test_start_waits_for_the_port_and_gives_up(monkeypatch: pytest.MonkeyPatch) -> None:
    spawned: list[list[str]] = []
    monkeypatch.setattr(service, "is_running", lambda port: False)
    monkeypatch.setattr(service.subprocess, "Popen", lambda cmd, **k: spawned.append(cmd))
    assert service.start_detached(CMD, 7777, wait_s=0.0) is False
    assert spawned == [CMD]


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
