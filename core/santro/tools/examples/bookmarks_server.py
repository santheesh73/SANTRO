"""Example tool server (docs/TOOLS.md): bookmarks stored in ``SANTRO_HOME/examples/``.

Run it the way the core does::

    python -m santro.tools.examples.bookmarks_server
"""

from __future__ import annotations

import json
from pathlib import Path

from pydantic import BaseModel, Field

from santro.tools.sdk import Tier, ToolContext, ToolError, ToolServer

server = ToolServer("bookmarks")


class Bookmark(BaseModel):
    title: str
    url: str
    tags: list[str] = []


def _store(ctx: ToolContext) -> Path:
    return ctx.home / "examples" / "bookmarks.json"


def _load(ctx: ToolContext) -> list[Bookmark]:
    path = _store(ctx)
    if not path.exists():
        return []
    return [Bookmark.model_validate(item) for item in json.loads(path.read_text("utf-8"))]


@server.tool(tier=Tier.READ, description="Find saved bookmarks, optionally only those with a tag.")
async def find(
    ctx: ToolContext, tag: str | None = None, limit: int = Field(20, ge=1, le=100)
) -> list[Bookmark]:
    items = [b for b in _load(ctx) if tag is None or tag in b.tags]
    return items[:limit]


@server.tool(tier=Tier.SAFE, description="Save a bookmark (a title and a URL) for later.")
async def add(ctx: ToolContext, title: str, url: str, tags: list[str] | None = None) -> Bookmark:
    if not url.startswith(("http://", "https://")):
        raise ToolError("invalid_args", "url must start with http:// or https://")
    bookmark = Bookmark(title=title, url=url, tags=tags or [])
    items = [*_load(ctx), bookmark]
    path = _store(ctx)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps([b.model_dump() for b in items], indent=2), "utf-8")
    ctx.log.info("bookmark.added", title=title)
    return bookmark


@server.tool(tier=Tier.WRITE, description="Delete every saved bookmark.")
async def clear(ctx: ToolContext) -> int:
    items = _load(ctx)
    _store(ctx).unlink(missing_ok=True)
    return len(items)


if __name__ == "__main__":
    server.run()
