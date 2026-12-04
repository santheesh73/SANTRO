"""``media`` tool server: play/pause, tracks, system volume and what's playing.

The OS work is in ``_os`` adapters: ``playerctl`` + ``wpctl``/``pactl`` on Linux, AppleScript on
macOS, media keys + Core Audio on Windows. All actions are reversible, so ``safe``; reads are
``read``.
"""

from __future__ import annotations

from pydantic import BaseModel, Field

from santro.tools.sdk import Tier, ToolContext, ToolServer
from santro.tools.servers import _os
from santro.tools.servers._os.base import NowPlaying, OsAdapter

server = ToolServer("media")
_adapter: OsAdapter | None = None


def adapter() -> OsAdapter:
    """This OS's adapter (tests replace ``_adapter``)."""
    global _adapter
    if _adapter is None:
        _adapter = _os.adapter()
    return _adapter


class Volume(BaseModel):
    level: int


class Done(BaseModel):
    ok: bool = True
    detail: str


@server.tool(tier=Tier.SAFE, description="Play or pause whatever media is playing (toggle).")
async def play_pause(ctx: ToolContext) -> Done:
    await adapter().play_pause()
    return Done(detail="Toggled play/pause")


@server.tool(tier=Tier.SAFE, name="next", description="Skip to the next track.")
async def next_track(ctx: ToolContext) -> Done:
    await adapter().next()
    return Done(detail="Next track")


@server.tool(tier=Tier.SAFE, description="Go back to the previous track.")
async def previous(ctx: ToolContext) -> Done:
    await adapter().previous()
    return Done(detail="Previous track")


@server.tool(tier=Tier.READ, description="Get the system output volume (0–100).")
async def volume_get(ctx: ToolContext) -> Volume:
    return Volume(level=max(0, min(100, await adapter().volume_get())))


@server.tool(tier=Tier.SAFE, description="Set the system output volume to a level from 0 to 100.")
async def volume_set(ctx: ToolContext, level: int = Field(ge=0, le=100)) -> Volume:
    await adapter().volume_set(level)
    return Volume(level=level)


@server.tool(
    tier=Tier.SAFE,
    description="Turn the system volume up or down by a step (-100 to 100), e.g. 10 for louder.",
)
async def volume_change(ctx: ToolContext, delta: int = Field(ge=-100, le=100)) -> Volume:
    current = adapter()
    level = max(0, min(100, await current.volume_get() + delta))
    await current.volume_set(level)
    return Volume(level=level)


@server.tool(tier=Tier.SAFE, description="Mute (on=true) or unmute (on=false) system audio.")
async def mute(ctx: ToolContext, on: bool = True) -> Done:
    await adapter().mute(on)
    return Done(detail="Muted" if on else "Unmuted")


@server.tool(
    tier=Tier.READ,
    description="What's playing right now (title, artist, player), where the OS reports it.",
)
async def now_playing(ctx: ToolContext) -> NowPlaying:
    return await adapter().now_playing()


if __name__ == "__main__":
    server.run()
