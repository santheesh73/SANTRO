"""Windows: media keys and window control through ``user32`` (ctypes), volume through
``pycaw`` (Core Audio), apps through the shell (``os.startfile``) and ``taskkill``.

``now_playing`` isn't supported (it would need the WinRT media session API). Every Windows-only call
sits under ``sys.platform == "win32"`` so the module imports, and type-checks, on any OS. CI also
type-checks it with ``mypy --platform win32``.
"""

from __future__ import annotations

import asyncio
import os
import sys

import psutil

from santro.tools.sdk import ToolError
from santro.tools.servers._os.base import AppTarget, NowPlaying, Runner, RunningApp

VK_MEDIA_NEXT, VK_MEDIA_PREV, VK_MEDIA_PLAY_PAUSE = 0xB0, 0xB1, 0xB3

if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    _user32 = ctypes.windll.user32
    _KEYUP = 0x0002
    _SW_RESTORE = 9
    _ENUM_PROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def _press(vk: int) -> None:
        _user32.keybd_event(vk, 0, 0, 0)
        _user32.keybd_event(vk, 0, _KEYUP, 0)

    def _endpoint() -> object:
        import comtypes
        from pycaw.pycaw import AudioUtilities

        comtypes.CoInitialize()
        return AudioUtilities.GetSpeakers().EndpointVolume

    def _volume_get() -> int:
        endpoint = _endpoint()
        return round(float(endpoint.GetMasterVolumeLevelScalar()) * 100)  # type: ignore[attr-defined]

    def _volume_set(level: int) -> None:
        _endpoint().SetMasterVolumeLevelScalar(level / 100, None)  # type: ignore[attr-defined]

    def _mute(on: bool) -> None:
        _endpoint().SetMute(1 if on else 0, None)  # type: ignore[attr-defined]

    def _windows() -> list[tuple[int, int]]:
        """(hwnd, pid) for every visible top-level window with a title."""
        found: list[tuple[int, int]] = []

        def visit(hwnd: int, _lparam: int) -> bool:
            if _user32.IsWindowVisible(hwnd) and _user32.GetWindowTextLengthW(hwnd) > 0:
                pid = wintypes.DWORD()
                _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                found.append((int(hwnd), int(pid.value)))
            return True

        _user32.EnumWindows(_ENUM_PROC(visit), 0)
        return found

    def _focus(pids: set[int]) -> bool:
        for hwnd, pid in _windows():
            if pid in pids:
                _user32.ShowWindow(hwnd, _SW_RESTORE)
                _user32.SetForegroundWindow(hwnd)
                return True
        return False

    def _lock() -> None:
        _user32.LockWorkStation()


def _not_windows() -> ToolError:
    return ToolError("unavailable", "This adapter only works on Windows")


def _pids(names: list[str]) -> set[int]:
    wanted = {n.lower() for n in names}
    return {
        int(proc.info["pid"])
        for proc in psutil.process_iter(["pid", "name"])
        if str(proc.info.get("name") or "").lower() in wanted
    }


class WindowsAdapter:
    def __init__(self, runner: Runner | None = None) -> None:
        self.run = runner or Runner()

    # ------------------------------------------------------------------ media

    async def _key(self, vk: int) -> None:
        if sys.platform == "win32":
            await asyncio.to_thread(_press, vk)
            return
        raise _not_windows()

    async def play_pause(self) -> None:
        await self._key(VK_MEDIA_PLAY_PAUSE)

    async def next(self) -> None:
        await self._key(VK_MEDIA_NEXT)

    async def previous(self) -> None:
        await self._key(VK_MEDIA_PREV)

    async def now_playing(self) -> NowPlaying:
        raise ToolError("unavailable", "Windows doesn't expose what's playing to Santro yet")

    async def volume_get(self) -> int:
        if sys.platform == "win32":
            return await asyncio.to_thread(_volume_get)
        raise _not_windows()

    async def volume_set(self, level: int) -> None:
        if sys.platform == "win32":
            await asyncio.to_thread(_volume_set, level)
            return
        raise _not_windows()

    async def mute(self, on: bool) -> None:
        if sys.platform == "win32":
            await asyncio.to_thread(_mute, on)
            return
        raise _not_windows()

    # ------------------------------------------------------------------ apps

    async def launch(self, target: AppTarget) -> None:
        for candidate in target.launch or [target.display]:
            path = self.run.which(candidate)
            if path:
                await self.run.spawn([path])
                return
            if await self._startfile(candidate):
                return
        raise ToolError("not_found", f"Can't find {target.display} on this PC")

    async def _startfile(self, target: str) -> bool:
        """Open via the shell (App Paths, URIs like ``spotify:``). False if Windows can't."""
        if sys.platform == "win32":
            try:
                await asyncio.to_thread(os.startfile, target)
            except OSError:
                return False
            return True
        raise _not_windows()

    async def focus(self, target: AppTarget) -> None:
        if sys.platform == "win32":
            pids = _pids(target.processes)
            if pids:
                focused = await asyncio.to_thread(_focus, pids)
                if focused:
                    return
            raise ToolError("not_found", f"{target.display} isn't open")
        raise _not_windows()

    async def list_running(self) -> list[RunningApp]:
        if sys.platform == "win32":
            seen: dict[str, RunningApp] = {}
            for _hwnd, pid in await asyncio.to_thread(_windows):
                try:
                    name = psutil.Process(pid).name()
                except psutil.Error:
                    continue
                seen.setdefault(name, RunningApp(name=name, pid=pid))
            return sorted(seen.values(), key=lambda app: app.name.lower())
        raise _not_windows()

    async def close(self, target: AppTarget) -> int:
        closed = 0
        for name in target.processes:
            # Without /F, taskkill asks the windows to close: apps can still save first.
            if (await self.run.run(["taskkill", "/IM", name])).ok:
                closed += 1
        return closed

    async def open_url(self, url: str) -> None:
        if not await self._startfile(url):
            raise ToolError("unavailable", "Windows couldn't open that link")

    async def lock_screen(self) -> None:
        if sys.platform == "win32":
            await asyncio.to_thread(_lock)
            return
        raise _not_windows()

    async def show_desktop(self) -> None:
        await self.run.run(
            [
                "powershell",
                "-NoProfile",
                "-Command",
                "(New-Object -ComObject Shell.Application).MinimizeAll()",
            ]
        )
