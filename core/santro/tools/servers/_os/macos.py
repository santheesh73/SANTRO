"""macOS: AppleScript (``osascript``) for media and apps, ``open`` for links, ``pmset`` to lock.

Media commands go to Spotify or Music, whichever is running (Spotify first).
"""

from __future__ import annotations

from santro.tools.sdk import ToolError
from santro.tools.servers._os.base import AppTarget, NowPlaying, Runner, RunningApp

PLAYERS = ("Spotify", "Music")


def applescript_string(value: str) -> str:
    """``value`` as a quoted AppleScript string literal."""
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


class MacAdapter:
    def __init__(self, runner: Runner | None = None) -> None:
        self.run = runner or Runner()

    async def osascript(self, script: str) -> str:
        result = await self.run.run(["osascript", "-e", script])
        if not result.ok:
            raise ToolError("internal", result.stderr or "osascript failed")
        return result.stdout

    # ------------------------------------------------------------------ media

    async def _player(self) -> str:
        for player in PLAYERS:
            running = await self.osascript(f"application {applescript_string(player)} is running")
            if running.strip() == "true":
                return player
        raise ToolError("unavailable", "Open Spotify or Music first")

    async def _tell_player(self, command: str) -> None:
        player = await self._player()
        await self.osascript(f"tell application {applescript_string(player)} to {command}")

    async def play_pause(self) -> None:
        await self._tell_player("playpause")

    async def next(self) -> None:
        await self._tell_player("next track")

    async def previous(self) -> None:
        await self._tell_player("previous track")

    async def now_playing(self) -> NowPlaying:
        player = await self._player()
        app = applescript_string(player)
        out = await self.osascript(
            f"tell application {app} to (player state as string) & tab & "
            "(artist of current track) & tab & (name of current track)"
        )
        status, artist, title = ([*out.split("\t"), "", "", ""])[:3]
        return NowPlaying(
            status=status or "stopped", title=title or None, artist=artist or None, player=player
        )

    async def volume_get(self) -> int:
        return int(await self.osascript("output volume of (get volume settings)"))

    async def volume_set(self, level: int) -> None:
        await self.osascript(f"set volume output volume {int(level)}")

    async def mute(self, on: bool) -> None:
        await self.osascript(f"set volume output muted {'true' if on else 'false'}")

    # ------------------------------------------------------------------ apps

    async def launch(self, target: AppTarget) -> None:
        for candidate in target.launch or [target.display]:
            if (await self.run.run(["open", "-a", candidate])).ok:
                return
        raise ToolError("not_found", f"Can't find {target.display} on this Mac")

    def _app_name(self, target: AppTarget) -> str:
        return target.launch[0] if target.launch else target.display

    async def focus(self, target: AppTarget) -> None:
        await self.osascript(
            f"tell application {applescript_string(self._app_name(target))} to activate"
        )

    async def list_running(self) -> list[RunningApp]:
        out = await self.osascript(
            'tell application "System Events" to get {name, unix id} of '
            "(every process whose background only is false)"
        )
        values = [v.strip() for v in out.split(",")]
        half = len(values) // 2
        apps = [
            RunningApp(name=name, pid=int(pid))
            for name, pid in zip(values[:half], values[half:], strict=False)
            if pid.isdigit()
        ]
        return sorted(apps, key=lambda app: app.name.lower())

    async def close(self, target: AppTarget) -> int:
        app = applescript_string(self._app_name(target))
        if (await self.osascript(f"application {app} is running")).strip() != "true":
            return 0
        await self.osascript(f"tell application {app} to quit")  # asks to save unsaved work
        return 1

    async def open_url(self, url: str) -> None:
        await self.run.run(["open", url])

    async def lock_screen(self) -> None:
        await self.run.run(["pmset", "displaysleepnow"])

    async def show_desktop(self) -> None:
        # F11 (Show Desktop). Needs Accessibility permission for the Santro app.
        await self.osascript('tell application "System Events" to key code 103')
