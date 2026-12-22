"""``apps`` tool server: open, focus, list and close apps; open links; lock the screen.

Names go through an alias table (``apps_aliases.toml`` next to this file, plus your own
``SANTRO_HOME/apps_aliases.toml``, which wins), so "vs code", "code" and "visual studio code" all
mean the same app, with the right command per OS. Unknown names are tried as given, but only as
the *name* of an app: a path, a link or a command line would open or run anything without asking.

``close`` is ``write``: the app may lose unsaved work. Everything else is ``safe``, apart from
``list_running``, which only reads.
"""

from __future__ import annotations

import re
import shlex
import tomllib
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from pydantic import BaseModel, Field

from santro.tools.sdk import Tier, ToolContext, ToolError, ToolServer
from santro.tools.servers import _os
from santro.tools.servers._os.base import AppTarget, OsAdapter, RunningApp

server = ToolServer("apps")
BUILTIN_ALIASES = Path(__file__).with_name("apps_aliases.toml")
USER_ALIASES = "apps_aliases.toml"
URL_SCHEMES = ("http", "https", "mailto")
_OTHER_SCHEME = re.compile(r"^[a-z][a-z0-9+.-]*:(?!\d)", re.IGNORECASE)
_NOT_A_NAME = re.compile(r"[\\/:%]")
_adapter: OsAdapter | None = None


def adapter() -> OsAdapter:
    """This OS's adapter (tests replace ``_adapter``)."""
    global _adapter
    if _adapter is None:
        _adapter = _os.adapter()
    return _adapter


class AppResult(BaseModel):
    app: str
    detail: str


# ----------------------------------------------------------------------------- aliases


def normalize(name: str) -> str:
    name = " ".join(name.lower().replace("_", " ").split())
    return re.sub(r"\s+app$", "", name).strip()


def load_aliases(home: Path) -> dict[str, dict[str, Any]]:
    tables: dict[str, dict[str, Any]] = tomllib.loads(BUILTIN_ALIASES.read_text(encoding="utf-8"))
    user = home / USER_ALIASES
    if user.is_file():
        try:
            mine = tomllib.loads(user.read_text(encoding="utf-8"))
        except tomllib.TOMLDecodeError as exc:
            raise ToolError("invalid_args", f"{user} isn't valid TOML: {exc}") from exc
        for key, table in mine.items():
            if isinstance(table, dict):
                tables[key] = {**tables.get(key, {}), **table}
    return tables


def resolve(name: str, home: Path, os_name: str | None = None) -> AppTarget:
    """The app ``name`` refers to on this OS (unknown names pass through as one plain name)."""
    system = os_name or _os.current()
    wanted = normalize(name)
    if not wanted:
        raise ToolError("invalid_args", "Which app?")
    for key, table in load_aliases(home).items():
        names = {normalize(key), *(normalize(str(n)) for n in table.get("names", []))}
        if wanted in names:
            return AppTarget(
                key=key,
                display=str(table.get("display", key)),
                launch=[str(c) for c in table.get(system, [])],
                processes=[str(p) for p in table.get(f"{system}_proc", [])],
            )
    raw = name.strip()
    if _NOT_A_NAME.search(raw) or raw.startswith((".", "-", "~")):
        raise ToolError("invalid_args", "Give the app's name, not a path, a link or a command")
    processes = [raw, f"{raw}.exe"] if system == "windows" else [raw]
    # Linux launch commands are command lines: quoted, the name can't bring arguments along.
    launch = [shlex.quote(raw) if system == "linux" else raw]
    return AppTarget(key=wanted, display=raw, launch=launch, processes=processes)


# ----------------------------------------------------------------------------- tools


@server.tool(
    tier=Tier.SAFE, description="Open (launch) an app by name, e.g. 'vs code' or 'spotify'."
)
async def launch(ctx: ToolContext, name: str = Field(min_length=1, max_length=100)) -> AppResult:
    target = resolve(name, ctx.home)
    await adapter().launch(target)
    return AppResult(app=target.display, detail=f"Opened {target.display}")


@server.tool(tier=Tier.SAFE, description="Bring an open app's window to the front.")
async def focus(ctx: ToolContext, name: str = Field(min_length=1, max_length=100)) -> AppResult:
    target = resolve(name, ctx.home)
    await adapter().focus(target)
    return AppResult(app=target.display, detail=f"Switched to {target.display}")


@server.tool(tier=Tier.READ, description="List the apps that are open right now.")
async def list_running(ctx: ToolContext) -> list[RunningApp]:
    return await adapter().list_running()


@server.tool(
    tier=Tier.WRITE,
    description="Close an app (it may lose unsaved work, so this asks first).",
)
async def close(ctx: ToolContext, name: str = Field(min_length=1, max_length=100)) -> AppResult:
    target = resolve(name, ctx.home)
    closed = await adapter().close(target)
    if not closed:
        raise ToolError("not_found", f"{target.display} isn't open")
    return AppResult(app=target.display, detail=f"Asked {target.display} to close")


@server.tool(
    tier=Tier.SAFE,
    description="Open a web link (http, https or mailto) in the default app.",
    sends=("url",),
)
async def open_url(ctx: ToolContext, url: str = Field(min_length=1, max_length=2000)) -> AppResult:
    url = url.strip()
    if "://" not in url and not url.lower().startswith("mailto:"):
        if _OTHER_SCHEME.match(url):  # javascript:, file:, data:… (but "localhost:8000" is a host)
            raise ToolError("invalid_args", "Only http(s) and mailto links can be opened")
        url = f"https://{url}"
    parsed = urlparse(url)
    if parsed.scheme not in URL_SCHEMES or (parsed.scheme != "mailto" and not parsed.hostname):
        raise ToolError("invalid_args", "Only http(s) and mailto links can be opened")
    await adapter().open_url(parsed.geturl())
    return AppResult(app="browser", detail=f"Opened {parsed.geturl()}")


@server.tool(tier=Tier.SAFE, description="Lock the computer's screen.")
async def lock_screen(ctx: ToolContext) -> AppResult:
    await adapter().lock_screen()
    return AppResult(app="system", detail="Locked the screen")


@server.tool(tier=Tier.SAFE, description="Minimise every window to show the desktop.")
async def show_desktop(ctx: ToolContext) -> AppResult:
    await adapter().show_desktop()
    return AppResult(app="system", detail="Showing the desktop")


if __name__ == "__main__":
    server.run()
