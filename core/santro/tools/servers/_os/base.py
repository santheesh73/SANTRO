"""What every OS adapter provides to the ``media`` and ``apps`` servers, plus the command runner.

Adapters never run commands directly: they go through a :class:`Runner`, so tests can swap in a
fake one and check the exact commands per platform without touching the machine.
"""

from __future__ import annotations

import asyncio
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from typing import Protocol

from pydantic import BaseModel

from santro.tools.sdk import ToolError


class NowPlaying(BaseModel):
    status: str  # playing | paused | stopped
    title: str | None = None
    artist: str | None = None
    player: str | None = None


class RunningApp(BaseModel):
    name: str
    pid: int


@dataclass(frozen=True, slots=True)
class AppTarget:
    """One app, resolved from the alias table (or a name we don't know, passed through)."""

    key: str
    display: str
    launch: list[str] = field(default_factory=list)
    """Things to try, in order, to start it on this OS (command, app name, .exe, URI…)."""
    processes: list[str] = field(default_factory=list)
    """Process names it runs as on this OS (to focus, close or detect it)."""


@dataclass(frozen=True, slots=True)
class Result:
    code: int
    stdout: str
    stderr: str

    @property
    def ok(self) -> bool:
        return self.code == 0


class Runner:
    """Runs fixed system commands (argv lists, never a shell)."""

    def which(self, name: str) -> str | None:
        return shutil.which(name)

    async def run(self, argv: list[str], timeout_s: float = 10.0) -> Result:
        try:
            process = await asyncio.create_subprocess_exec(
                *argv,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
        except FileNotFoundError as exc:
            raise ToolError("unavailable", f"{argv[0]} isn't installed") from exc
        try:
            out, err = await asyncio.wait_for(process.communicate(), timeout_s)
        except TimeoutError as exc:
            process.kill()
            raise ToolError("timeout", f"{argv[0]} didn't finish in time") from exc
        return Result(
            process.returncode or 0,
            out.decode(errors="replace").strip(),
            err.decode(errors="replace").strip(),
        )

    async def spawn(self, argv: list[str]) -> None:
        """Start a program detached from Santro (it keeps running after the core stops)."""

        def start() -> None:
            kwargs: dict[str, object] = {
                "stdin": subprocess.DEVNULL,
                "stdout": subprocess.DEVNULL,
                "stderr": subprocess.DEVNULL,
            }
            if sys.platform == "win32":
                kwargs["creationflags"] = (
                    subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
                )
            else:
                kwargs["start_new_session"] = True
            subprocess.Popen(argv, **kwargs)  # type: ignore[call-overload]  # noqa: S603

        try:
            await asyncio.to_thread(start)
        except FileNotFoundError as exc:
            raise ToolError("not_found", f"Can't find {argv[0]}") from exc


class OsAdapter(Protocol):
    """Media and app control for one operating system."""

    async def play_pause(self) -> None: ...
    async def next(self) -> None: ...
    async def previous(self) -> None: ...
    async def volume_get(self) -> int: ...
    async def volume_set(self, level: int) -> None: ...
    async def mute(self, on: bool) -> None: ...
    async def now_playing(self) -> NowPlaying: ...

    async def launch(self, target: AppTarget) -> None: ...
    async def focus(self, target: AppTarget) -> None: ...
    async def list_running(self) -> list[RunningApp]: ...
    async def close(self, target: AppTarget) -> int: ...
    async def open_url(self, url: str) -> None: ...
    async def lock_screen(self) -> None: ...
    async def show_desktop(self) -> None: ...


def missing(tool: str, install: str) -> ToolError:
    return ToolError("unavailable", f"{tool} isn't installed. {install}")
