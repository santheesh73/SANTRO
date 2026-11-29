"""OS adapters for ``media``/``apps``: the exact commands per platform, via a fake runner
(nothing runs on this machine)."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from santro.tools.sdk import ToolError
from santro.tools.servers._os.base import AppTarget, Result, Runner
from santro.tools.servers._os.linux import LinuxAdapter
from santro.tools.servers._os.macos import MacAdapter, applescript_string
from santro.tools.servers._os.windows import WindowsAdapter


class FakeRunner(Runner):
    def __init__(
        self,
        installed: set[str],
        answer: Callable[[list[str]], Result] = lambda argv: Result(0, "", ""),
    ) -> None:
        self.installed = installed
        self.answer = answer
        self.ran: list[list[str]] = []
        self.spawned: list[list[str]] = []

    def which(self, name: str) -> str | None:
        return f"/usr/bin/{name}" if name in self.installed else None

    async def run(self, argv: list[str], timeout_s: float = 10.0) -> Result:
        self.ran.append(argv)
        return self.answer(argv)

    async def spawn(self, argv: list[str]) -> None:
        self.spawned.append(argv)


VSCODE = AppTarget("vscode", "VS Code", ["code", "codium"], ["code"])
WRITER = AppTarget("word", "Word", ["libreoffice --writer"], ["soffice.bin"])


# ----------------------------------------------------------------------------- linux


async def test_linux_media_uses_playerctl() -> None:
    runner = FakeRunner({"playerctl"})
    linux = LinuxAdapter(runner)
    await linux.play_pause()
    await linux.next()
    await linux.previous()
    assert runner.ran == [
        ["playerctl", "play-pause"],
        ["playerctl", "next"],
        ["playerctl", "previous"],
    ]


async def test_linux_media_errors_are_actionable() -> None:
    with pytest.raises(ToolError, match="sudo apt install playerctl"):
        await LinuxAdapter(FakeRunner(set())).play_pause()
    none = FakeRunner({"playerctl"}, lambda argv: Result(1, "", "No players found"))
    with pytest.raises(ToolError, match="No media player is open"):
        await LinuxAdapter(none).next()


async def test_linux_now_playing() -> None:
    runner = FakeRunner(
        {"playerctl"}, lambda argv: Result(0, "Playing\tA. R. Rahman\tJai Ho\tspotify", "")
    )
    playing = await LinuxAdapter(runner).now_playing()
    assert playing.model_dump() == {
        "status": "playing",
        "title": "Jai Ho",
        "artist": "A. R. Rahman",
        "player": "spotify",
    }


async def test_linux_volume_prefers_pipewire() -> None:
    runner = FakeRunner({"wpctl", "pactl"}, lambda argv: Result(0, "Volume: 0.45 [MUTED]", ""))
    linux = LinuxAdapter(runner)
    assert await linux.volume_get() == 45
    await linux.volume_set(70)
    await linux.mute(True)
    assert runner.ran[1:] == [
        ["wpctl", "set-volume", "@DEFAULT_AUDIO_SINK@", "0.70"],
        ["wpctl", "set-mute", "@DEFAULT_AUDIO_SINK@", "1"],
    ]


async def test_linux_volume_falls_back_to_pulseaudio() -> None:
    out = "Volume: front-left: 29491 /  45% / -20.81 dB,   front-right: 29491 /  45%"
    runner = FakeRunner({"pactl"}, lambda argv: Result(0, out, ""))
    linux = LinuxAdapter(runner)
    assert await linux.volume_get() == 45
    await linux.volume_set(30)
    await linux.mute(False)
    assert runner.ran[1:] == [
        ["pactl", "set-sink-volume", "@DEFAULT_SINK@", "30%"],
        ["pactl", "set-sink-mute", "@DEFAULT_SINK@", "0"],
    ]
    with pytest.raises(ToolError, match="isn't installed"):
        await LinuxAdapter(FakeRunner(set())).volume_get()


async def test_linux_launch_tries_candidates_and_splits_arguments() -> None:
    runner = FakeRunner({"codium", "libreoffice"})
    linux = LinuxAdapter(runner)
    await linux.launch(VSCODE)
    await linux.launch(WRITER)
    assert runner.spawned == [["codium"], ["libreoffice", "--writer"]]
    with pytest.raises(ToolError) as excinfo:
        await LinuxAdapter(FakeRunner(set())).launch(VSCODE)
    assert excinfo.value.code == "not_found"


async def test_linux_window_tools() -> None:
    runner = FakeRunner({"wmctrl", "xdg-open", "loginctl"})
    linux = LinuxAdapter(runner)
    await linux.focus(VSCODE)
    await linux.show_desktop()
    await linux.open_url("https://example.com")
    await linux.lock_screen()
    assert runner.ran == [
        ["wmctrl", "-a", "VS Code"],
        ["wmctrl", "-k", "on"],
        ["loginctl", "lock-session"],
    ]
    assert runner.spawned == [["xdg-open", "https://example.com"]]
    with pytest.raises(ToolError, match="wmctrl"):
        await LinuxAdapter(FakeRunner(set())).focus(VSCODE)


# ----------------------------------------------------------------------------- macOS


def test_applescript_quoting() -> None:
    assert applescript_string('Say "hi" \\ there') == '"Say \\"hi\\" \\\\ there"'


async def test_macos_media_talks_to_the_running_player() -> None:
    def answer(argv: list[str]) -> Result:
        script = argv[-1]
        if script == 'application "Spotify" is running':
            return Result(0, "false", "")
        if script == 'application "Music" is running':
            return Result(0, "true", "")
        if script.startswith("output volume"):
            return Result(0, "42", "")
        return Result(0, "", "")

    runner = FakeRunner(set(), answer)
    mac = MacAdapter(runner)
    await mac.play_pause()
    assert runner.ran[-1] == ["osascript", "-e", 'tell application "Music" to playpause']
    assert await mac.volume_get() == 42
    await mac.volume_set(10)
    await mac.mute(True)
    assert runner.ran[-2:] == [
        ["osascript", "-e", "set volume output volume 10"],
        ["osascript", "-e", "set volume output muted true"],
    ]


async def test_macos_no_player() -> None:
    mac = MacAdapter(FakeRunner(set(), lambda argv: Result(0, "false", "")))
    with pytest.raises(ToolError, match="Open Spotify or Music"):
        await mac.next()


async def test_macos_apps() -> None:
    runner = FakeRunner(
        set(), lambda argv: Result(0, "true" if "is running" in argv[-1] else "", "")
    )
    mac = MacAdapter(runner)
    target = AppTarget("vscode", "VS Code", ["Visual Studio Code"], ["Code"])
    await mac.launch(target)
    await mac.focus(target)
    assert await mac.close(target) == 1
    await mac.open_url("https://example.com")
    await mac.lock_screen()
    assert runner.ran[0] == ["open", "-a", "Visual Studio Code"]
    assert runner.ran[1] == ["osascript", "-e", 'tell application "Visual Studio Code" to activate']
    assert ["osascript", "-e", 'tell application "Visual Studio Code" to quit'] in runner.ran
    assert runner.ran[-2:] == [["open", "https://example.com"], ["pmset", "displaysleepnow"]]


async def test_macos_list_running_parses_system_events() -> None:
    runner = FakeRunner(set(), lambda argv: Result(0, "Finder, Safari, Code, 301, 455, 902", ""))
    apps = await MacAdapter(runner).list_running()
    assert [(a.name, a.pid) for a in apps] == [("Code", 902), ("Finder", 301), ("Safari", 455)]


# ----------------------------------------------------------------------------- Windows


async def test_windows_close_is_graceful_and_counts() -> None:
    runner = FakeRunner(set(), lambda argv: Result(0 if argv[-1] == "Code.exe" else 128, "", ""))
    windows = WindowsAdapter(runner)
    target = AppTarget("vscode", "VS Code", ["code"], ["Code.exe", "Other.exe"])
    assert await windows.close(target) == 1
    assert runner.ran == [["taskkill", "/IM", "Code.exe"], ["taskkill", "/IM", "Other.exe"]]
    assert all("/F" not in argv for argv in runner.ran), "never force-kill: apps can save first"


async def test_windows_launch_prefers_path_commands() -> None:
    runner = FakeRunner({"code"})
    await WindowsAdapter(runner).launch(VSCODE)
    assert runner.spawned == [["/usr/bin/code"]]


async def test_windows_show_desktop_and_now_playing() -> None:
    runner = FakeRunner(set())
    windows = WindowsAdapter(runner)
    await windows.show_desktop()
    assert runner.ran[0][:3] == ["powershell", "-NoProfile", "-Command"]
    with pytest.raises(ToolError) as excinfo:
        await windows.now_playing()
    assert excinfo.value.code == "unavailable"
