"""``fs`` tool server: files inside ``settings.fs.allowed_roots`` only.

Paths are resolved (symlinks, ``..``) before every containment check. Reads are size-limited and
extract text from PDF/DOCX. ``delete`` never destroys anything: it moves to ``SANTRO_HOME/trash``.
"""

from __future__ import annotations

import asyncio
import builtins
import fnmatch
import shutil
import time
from datetime import UTC, datetime
from pathlib import Path

from pydantic import BaseModel, Field

from santro.memory.ingest import SKIP_DIRS, extract_text
from santro.tools.sandbox import allowed_roots, resolve_inside
from santro.tools.sdk import Tier, ToolContext, ToolError, ToolServer

server = ToolServer("fs")

MAX_READ_BYTES = 10 * 1024 * 1024
MAX_SEARCH_FILES = 20_000
MAX_CONTENT_SCAN_BYTES = 2 * 1024 * 1024
SEARCH_BUDGET_S = 10.0
EXTRACTED_SUFFIXES = frozenset({".pdf", ".docx"})


class Entry(BaseModel):
    path: str
    name: str
    type: str  # file | dir
    size: int | None
    modified: str


class SearchHit(Entry):
    snippet: str | None = None


class FileContent(BaseModel):
    path: str
    content: str
    size: int
    truncated: bool


class Written(BaseModel):
    path: str
    bytes: int


class Moved(BaseModel):
    source: str
    destination: str


def _entry[E: Entry](path: Path, cls: type[E] = Entry) -> E:  # type: ignore[assignment]
    stat = path.stat()
    return cls(
        path=str(path),
        name=path.name,
        type="dir" if path.is_dir() else "file",
        size=None if path.is_dir() else stat.st_size,
        modified=datetime.fromtimestamp(stat.st_mtime, UTC).isoformat(timespec="seconds"),
    )


def _skipped(path: Path, root: Path) -> bool:
    return any(
        part in SKIP_DIRS or part.startswith(".") for part in path.relative_to(root).parts[:-1]
    )


def _looks_binary(data: bytes) -> bool:
    return b"\x00" in data[:8192]


def _search_sync(
    roots: builtins.list[Path], query: str, content: bool, limit: int
) -> builtins.list[SearchHit]:
    pattern = query if any(c in query for c in "*?[") else f"*{query}*"
    needle = query.lower()
    hits: builtins.list[SearchHit] = []
    seen = 0
    deadline = time.monotonic() + SEARCH_BUDGET_S
    for root in roots:
        for path in root.rglob("*"):
            seen += 1
            if seen > MAX_SEARCH_FILES or time.monotonic() > deadline or len(hits) >= limit:
                return hits
            try:
                if _skipped(path, root) or path.is_symlink():
                    continue
                if fnmatch.fnmatch(path.name.lower(), pattern.lower()):
                    hits.append(_entry(path, SearchHit))
                    continue
                if content and path.is_file() and path.stat().st_size <= MAX_CONTENT_SCAN_BYTES:
                    data = path.read_bytes()
                    if _looks_binary(data):
                        continue
                    text = data.decode("utf-8", errors="ignore")
                    index = text.lower().find(needle)
                    if index >= 0:
                        hit = _entry(path, SearchHit)
                        snippet = text[max(0, index - 80) : index + 120].replace("\n", " ")
                        hits.append(hit.model_copy(update={"snippet": snippet.strip()}))
            except OSError:
                continue
    return hits


@server.tool(
    tier=Tier.READ,
    description=(
        "Find files by name (substring or glob like '*.pdf') inside the allowed folders; "
        "set content=true to also search inside text files."
    ),
)
async def search(
    ctx: ToolContext,
    query: str = Field(min_length=1, max_length=200),
    folder: str | None = None,
    content: bool = False,
    limit: int = Field(20, ge=1, le=100),
) -> builtins.list[SearchHit]:
    roots = allowed_roots(ctx.settings)
    if folder is not None:
        roots = [resolve_inside(folder, roots, must_exist=True)]
    return await asyncio.to_thread(_search_sync, roots, query, content, limit)


def _read_sync(path: Path, max_chars: int) -> FileContent:
    if not path.is_file():
        raise ToolError("invalid_args", f"{path} is not a file")
    size = path.stat().st_size
    if size > MAX_READ_BYTES:
        raise ToolError("invalid_args", f"{path.name} is too large to read ({size} bytes)")
    if path.suffix.lower() in EXTRACTED_SUFFIXES:
        try:
            text = extract_text(path)
        except Exception as exc:
            raise ToolError("invalid_args", f"Can't extract text from {path.name}") from exc
    else:
        data = path.read_bytes()
        if _looks_binary(data):
            raise ToolError("invalid_args", f"{path.name} is a binary file")
        text = data.decode("utf-8", errors="replace")
    return FileContent(
        path=str(path), content=text[:max_chars], size=size, truncated=len(text) > max_chars
    )


@server.tool(
    tier=Tier.READ,
    description="Read a text, Markdown, code, PDF or Word file inside the allowed folders.",
    untrusted_output=True,
)
async def read(
    ctx: ToolContext, path: str, max_chars: int = Field(20_000, ge=100, le=200_000)
) -> FileContent:
    target = resolve_inside(path, allowed_roots(ctx.settings), must_exist=True)
    return await asyncio.to_thread(_read_sync, target, max_chars)


@server.tool(
    name="list",
    tier=Tier.READ,
    description="List a folder's contents (or the allowed folders when no path is given).",
)
async def list_folder(
    ctx: ToolContext, path: str | None = None, limit: int = Field(200, ge=1, le=1000)
) -> builtins.list[Entry]:
    roots = allowed_roots(ctx.settings)
    if path is None:
        return [_entry(root) for root in roots]
    folder = resolve_inside(path, roots, must_exist=True)
    if not folder.is_dir():
        raise ToolError("invalid_args", f"{path} is not a folder")

    def listing() -> builtins.list[Entry]:
        children = sorted(folder.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower()))
        return [_entry(child) for child in children[:limit]]

    return await asyncio.to_thread(listing)


@server.tool(
    tier=Tier.WRITE,
    description="Create or overwrite a text file inside the allowed folders.",
)
async def write(
    ctx: ToolContext,
    path: str,
    content: str = Field(max_length=5_000_000),
    overwrite: bool = False,
) -> Written:
    target = resolve_inside(path, allowed_roots(ctx.settings))
    if target.is_dir():
        raise ToolError("invalid_args", f"{path} is a folder")
    if target.exists() and not overwrite:
        raise ToolError("invalid_args", f"{path} already exists (pass overwrite=true to replace)")

    def store() -> int:
        target.parent.mkdir(parents=True, exist_ok=True)
        data = content.encode("utf-8")
        target.write_bytes(data)
        return len(data)

    return Written(path=str(target), bytes=await asyncio.to_thread(store))


@server.tool(
    tier=Tier.WRITE, description="Move or rename a file or folder inside the allowed folders."
)
async def move(ctx: ToolContext, source: str, destination: str) -> Moved:
    roots = allowed_roots(ctx.settings)
    src = resolve_inside(source, roots, must_exist=True)
    dst = resolve_inside(destination, roots)
    if src in roots:
        raise ToolError("permission", "An allowed folder itself can't be moved")
    if dst.is_dir():
        dst = dst / src.name
    if dst.exists():
        raise ToolError("invalid_args", f"{dst} already exists")

    def relocate() -> None:
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(src), str(dst))

    await asyncio.to_thread(relocate)
    return Moved(source=str(src), destination=str(dst))


@server.tool(
    tier=Tier.DANGEROUS,
    description="Delete a file or folder by moving it to Santro's trash (recoverable).",
)
async def delete(ctx: ToolContext, path: str) -> Moved:
    roots = allowed_roots(ctx.settings)
    target = resolve_inside(path, roots, must_exist=True)
    if target in roots:
        raise ToolError("permission", "An allowed folder itself can't be deleted")
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%f")
    trash = ctx.home / "trash" / f"{stamp}_{target.name}"

    def to_trash() -> None:
        trash.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(target), str(trash))

    await asyncio.to_thread(to_trash)
    ctx.log.info("fs.trashed", trash=str(trash))
    return Moved(source=str(target), destination=str(trash))


if __name__ == "__main__":
    server.run()
