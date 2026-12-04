"""Linux: ``playerctl`` (MPRIS players), ``wpctl`` (PipeWire) or ``pactl`` (PulseAudio) for
volume, ``wmctrl`` for windows, ``xdg-open`` for links, ``loginctl`` to lock."""

from __future__ import annotations

import re
import shlex

import psutil

from santro.tools.sdk import ToolError
from santro.tools.servers._os.base import AppTarget, NowPlaying, Runner, RunningApp, missing

PLAYERCTL = "Install playerctl (e.g. `sudo apt install playerctl`)."
VOLUME = (
    "Install PipeWire's wpctl or PulseAudio's pactl (e.g. `sudo apt install pulseaudio-utils`)."
)
WMCTRL = "Install wmctrl (e.g. `sudo apt install wmctrl`)."
SINK_WP = "@DEFAULT_AUDIO_SINK@"
SINK_PA = "@DEFAULT_SINK@"


class LinuxAdapter:
    def __init__(self, runner: Runner | None = None) -> None:
        self.run = runner or Runner()

    # ------------------------------------------------------------------ media

    async def _playerctl(self, *args: str) -> str:
        if not self.run.which("playerctl"):
            raise missing("playerctl", PLAYERCTL)
        result = await self.run.run(["playerctl", *args])
        if not result.ok:
            if "No players found" in (result.stderr + result.stdout):
                raise ToolError("unavailable", "No media player is open")
            raise ToolError("internal", result.stderr or "playerctl failed")
        return result.stdout

    async def play_pause(self) -> None:
        await self._playerctl("play-pause")

    async def next(self) -> None:
        await self._playerctl("next")

    async def previous(self) -> None:
        await self._playerctl("previous")

    async def now_playing(self) -> NowPlaying:
        out = await self._playerctl(
            "metadata", "--format", "{{status}}\t{{artist}}\t{{title}}\t{{playerName}}"
        )
        status, artist, title, player = ([*out.split("\t"), "", "", "", ""])[:4]
        return NowPlaying(
            status=status.lower() or "stopped",
            title=title or None,
            artist=artist or None,
            player=player or None,
        )

    def _mixer(self) -> str:
        if self.run.which("wpctl"):
            return "wpctl"
        if self.run.which("pactl"):
            return "pactl"
        raise missing("A volume control", VOLUME)

    async def volume_get(self) -> int:
        if self._mixer() == "wpctl":
            out = (await self.run.run(["wpctl", "get-volume", SINK_WP])).stdout
            match = re.search(r"Volume:\s*([\d.]+)", out)
            if not match:
                raise ToolError("internal", f"Unexpected wpctl output: {out[:80]}")
            return round(float(match[1]) * 100)
        out = (await self.run.run(["pactl", "get-sink-volume", SINK_PA])).stdout
        match = re.search(r"(\d+)%", out)
        if not match:
            raise ToolError("internal", f"Unexpected pactl output: {out[:80]}")
        return int(match[1])

    async def volume_set(self, level: int) -> None:
        if self._mixer() == "wpctl":
            await self.run.run(["wpctl", "set-volume", SINK_WP, f"{level / 100:.2f}"])
        else:
            await self.run.run(["pactl", "set-sink-volume", SINK_PA, f"{level}%"])

    async def mute(self, on: bool) -> None:
        flag = "1" if on else "0"
        if self._mixer() == "wpctl":
            await self.run.run(["wpctl", "set-mute", SINK_WP, flag])
        else:
            await self.run.run(["pactl", "set-sink-mute", SINK_PA, flag])

    # ------------------------------------------------------------------ apps

    async def launch(self, target: AppTarget) -> None:
        for candidate in target.launch:
            if candidate.endswith(".desktop") and self.run.which("gtk-launch"):
                result = await self.run.run(["gtk-launch", candidate.removesuffix(".desktop")])
                if result.ok:
                    return
            elif (argv := shlex.split(candidate)) and self.run.which(argv[0]):
                await self.run.spawn(argv)
                return
        raise ToolError("not_found", f"Can't find {target.display} on this computer")

    async def focus(self, target: AppTarget) -> None:
        if not self.run.which("wmctrl"):
            raise missing("wmctrl", WMCTRL)
        for name in [target.display, *target.processes]:
            if (await self.run.run(["wmctrl", "-a", name])).ok:
                return
        raise ToolError("not_found", f"{target.display} isn't open")

    async def list_running(self) -> list[RunningApp]:
        """Apps with a window (via ``wmctrl -lp``), or every user process if wmctrl is missing."""
        pids: set[int] | None = None
        if self.run.which("wmctrl"):
            out = (await self.run.run(["wmctrl", "-lp"])).stdout
            pids = {int(parts[2]) for line in out.splitlines() if len(parts := line.split()) > 2}
        seen: dict[str, RunningApp] = {}
        for proc in psutil.process_iter(["pid", "name"]):
            name = str(proc.info.get("name") or "")
            if name and (pids is None or proc.info["pid"] in pids) and name not in seen:
                seen[name] = RunningApp(name=name, pid=int(proc.info["pid"]))
        return sorted(seen.values(), key=lambda app: app.name.lower())

    async def close(self, target: AppTarget) -> int:
        names = {n.lower() for n in target.processes}
        closed = 0
        for proc in psutil.process_iter(["name"]):
            if str(proc.info.get("name") or "").lower() in names:
                try:
                    proc.terminate()  # SIGTERM: the app can still save and exit cleanly
                    closed += 1
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    continue
        return closed

    async def open_url(self, url: str) -> None:
        if not self.run.which("xdg-open"):
            raise missing("xdg-open", "Install xdg-utils.")
        await self.run.spawn(["xdg-open", url])

    async def lock_screen(self) -> None:
        if self.run.which("loginctl") and (await self.run.run(["loginctl", "lock-session"])).ok:
            return
        if (
            self.run.which("xdg-screensaver")
            and (await self.run.run(["xdg-screensaver", "lock"])).ok
        ):
            return
        raise ToolError("unavailable", "Couldn't lock the screen (no loginctl or xdg-screensaver)")

    async def show_desktop(self) -> None:
        if not self.run.which("wmctrl"):
            raise missing("wmctrl", WMCTRL)
        await self.run.run(["wmctrl", "-k", "on"])
