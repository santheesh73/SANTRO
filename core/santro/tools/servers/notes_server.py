"""``notes`` tool server: markdown notes and a todo list in ``SANTRO_HOME/notes``.

* A note is ``notes/<id>.md``: YAML-ish front-matter (``title``, ``created``, ``updated``) then the
  markdown body. The id is a slug of the title, made unique with ``-2``, ``-3``…
* Todos live in ``notes/todos.md`` as GFM checkboxes, one per line, so the file stays readable and
  editable by hand: ``- [ ] Submit assignment (due 2026-12-01) <!-- t:4k2m9q -->``. The hidden
  comment is a stable id; lines added by hand get one the next time the list is read.
* Everything stays inside ``SANTRO_HOME``, so output is trusted. ``delete`` moves a note to
  ``SANTRO_HOME/trash`` instead of destroying it.
"""

from __future__ import annotations

import asyncio
import os
import re
import secrets
import shutil
from datetime import UTC, date, datetime
from pathlib import Path

from pydantic import BaseModel, Field

from santro.tools.sdk import Tier, ToolContext, ToolError, ToolServer

server = ToolServer("notes")

TODOS_FILE = "todos.md"
PREVIEW_CHARS = 160
MAX_BODY_CHARS = 200_000
_ID = re.compile(r"^[a-z0-9][a-z0-9-]{0,79}$")
_FRONT = re.compile(r"\A---\n(?P<meta>.*?)\n---\n?", re.S)
_TODO = re.compile(
    r"^(?P<indent>\s*)[-*] \[(?P<mark>[ xX])\] (?P<text>.*?)"
    r"(?: \(due (?P<due>\d{4}-\d{2}-\d{2})\))?(?: <!-- t:(?P<id>[a-z0-9]+) -->)?\s*$"
)
_lock = asyncio.Lock()  # one writer at a time within this server process


class Note(BaseModel):
    id: str
    title: str
    preview: str
    updated: str


class NoteContent(BaseModel):
    id: str
    title: str
    body: str
    created: str
    updated: str


class Todo(BaseModel):
    id: str
    text: str
    done: bool
    due: str | None = None


# ----------------------------------------------------------------------------- files


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def notes_dir(ctx: ToolContext) -> Path:
    folder = ctx.home / "notes"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def _save(path: Path, text: str) -> None:
    """Write next to the file, then swap: a power cut leaves the old text or the new, not half."""
    path = path.resolve()  # a linked file stays a link
    tmp = path.with_name(f".{path.name}.tmp")
    with tmp.open("w", encoding="utf-8") as handle:
        handle.write(text)
        handle.flush()
        os.fsync(handle.fileno())
    tmp.replace(path)


def slugify(title: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:60].strip("-")
    return slug or "note"


def _path(ctx: ToolContext, note_id: str) -> Path:
    if not _ID.match(note_id) or note_id == TODOS_FILE.removesuffix(".md"):
        raise ToolError("not_found", f"No note with id {note_id!r}")
    path = notes_dir(ctx) / f"{note_id}.md"
    if not path.is_file():
        raise ToolError("not_found", f"No note with id {note_id!r}")
    return path


def parse_note(note_id: str, raw: str, fallback_time: str) -> NoteContent:
    meta: dict[str, str] = {}
    body = raw
    match = _FRONT.match(raw)
    if match:
        body = raw[match.end() :]
        for line in match["meta"].splitlines():
            key, sep, value = line.partition(":")
            if sep:
                meta[key.strip()] = value.strip().strip('"')
    title = meta.get("title") or next(
        (line.lstrip("# ").strip() for line in body.splitlines() if line.strip()), note_id
    )
    return NoteContent(
        id=note_id,
        title=title,
        body=body.strip("\n"),
        created=meta.get("created", fallback_time),
        updated=meta.get("updated", fallback_time),
    )


def render_note(note: NoteContent) -> str:
    title = note.title.replace("\n", " ").replace('"', "'")
    return (
        f'---\ntitle: "{title}"\ncreated: {note.created}\nupdated: {note.updated}\n---\n\n'
        f"{note.body.rstrip()}\n"
    )


def _mtime(path: Path) -> str:
    stamp = datetime.fromtimestamp(path.stat().st_mtime, UTC)
    return stamp.isoformat(timespec="seconds").replace("+00:00", "Z")


def _load(path: Path) -> NoteContent:
    return parse_note(path.stem, path.read_text(encoding="utf-8", errors="replace"), _mtime(path))


def _summary(note: NoteContent) -> Note:
    preview = " ".join(note.body.split())
    if len(preview) > PREVIEW_CHARS:
        preview = preview[: PREVIEW_CHARS - 1] + "…"
    return Note(id=note.id, title=note.title, preview=preview, updated=note.updated)


def _all_notes(ctx: ToolContext) -> list[NoteContent]:
    notes = [
        _load(path)
        for path in notes_dir(ctx).glob("*.md")
        if path.name != TODOS_FILE and _ID.match(path.stem)
    ]
    return sorted(notes, key=lambda n: n.updated, reverse=True)


# ----------------------------------------------------------------------------- notes


@server.tool(
    tier=Tier.READ,
    name="list",
    description="List notes (newest first), optionally only those matching a search query.",
)
async def list_notes(
    ctx: ToolContext, query: str | None = None, limit: int = Field(20, ge=1, le=100)
) -> list[Note]:
    notes = await asyncio.to_thread(_all_notes, ctx)
    if query and query.strip():
        needle = query.strip().casefold()
        notes = [n for n in notes if needle in f"{n.title}\n{n.body}".casefold()]
    return [_summary(n) for n in notes[:limit]]


@server.tool(tier=Tier.READ, description="Read one note in full by its id (from notes.list).")
async def read(ctx: ToolContext, id: str) -> NoteContent:
    return await asyncio.to_thread(lambda: _load(_path(ctx, id)))


@server.tool(tier=Tier.SAFE, description="Create a new markdown note with a title and body.")
async def create(
    ctx: ToolContext,
    title: str = Field(min_length=1, max_length=200),
    body: str = Field("", max_length=MAX_BODY_CHARS),
) -> Note:
    def write() -> Note:
        folder = notes_dir(ctx)
        base = slugify(title)
        note_id, n = base, 1
        while (folder / f"{note_id}.md").exists() or note_id == "todos":
            n += 1
            note_id = f"{base}-{n}"
        now = _now()
        note = NoteContent(id=note_id, title=title.strip(), body=body, created=now, updated=now)
        _save(folder / f"{note_id}.md", render_note(note))
        return _summary(note)

    async with _lock:
        return await asyncio.to_thread(write)


@server.tool(tier=Tier.SAFE, description="Add text to the end of an existing note.")
async def append(
    ctx: ToolContext,
    id: str,
    text: str = Field(min_length=1, max_length=MAX_BODY_CHARS),
) -> Note:
    def write() -> Note:
        path = _path(ctx, id)
        note = _load(path)
        body = f"{note.body}\n\n{text.strip()}" if note.body.strip() else text.strip()
        updated = note.model_copy(update={"body": body, "updated": _now()})
        _save(path, render_note(updated))
        return _summary(updated)

    async with _lock:
        return await asyncio.to_thread(write)


@server.tool(tier=Tier.WRITE, description="Delete a note (it is moved to Santro's trash folder).")
async def delete(ctx: ToolContext, id: str) -> Note:
    def move() -> Note:
        path = _path(ctx, id)
        note = _summary(_load(path))
        trash = ctx.home / "trash"
        trash.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S")
        shutil.move(str(path), str(trash / f"note-{id}-{stamp}.md"))
        return note

    async with _lock:
        return await asyncio.to_thread(move)


# ----------------------------------------------------------------------------- todos


def _todo_path(ctx: ToolContext) -> Path:
    return notes_dir(ctx) / TODOS_FILE


def _new_todo_id(taken: set[str]) -> str:
    while True:
        candidate = secrets.token_hex(3)
        if candidate not in taken:
            return candidate


def render_todo(todo: Todo) -> str:
    due = f" (due {todo.due})" if todo.due else ""
    return f"- [{'x' if todo.done else ' '}] {todo.text}{due} <!-- t:{todo.id} -->"


def read_todos(path: Path) -> list[Todo]:
    """Parse ``todos.md``, giving id-less lines (added by hand) an id and saving it."""
    if not path.exists():
        return []
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    todos: list[Todo] = []
    taken = {m["id"] for line in lines if (m := _TODO.match(line)) and m["id"]}
    changed = False
    for index, line in enumerate(lines):
        match = _TODO.match(line)
        if not match:
            continue
        todo_id = match["id"]
        if not todo_id:
            todo_id = _new_todo_id(taken)
            taken.add(todo_id)
            changed = True
        todo = Todo(
            id=todo_id, text=match["text"].strip(), done=match["mark"] != " ", due=match["due"]
        )
        lines[index] = match["indent"] + render_todo(todo)
        todos.append(todo)
    if changed:
        _save(path, "\n".join(lines) + "\n")
    return todos


@server.tool(tier=Tier.READ, description="List todos (open ones, or all with include_done).")
async def todo_list(ctx: ToolContext, include_done: bool = False) -> list[Todo]:
    async with _lock:
        todos = await asyncio.to_thread(read_todos, _todo_path(ctx))
    return [t for t in todos if include_done or not t.done]


@server.tool(tier=Tier.SAFE, description="Add a todo, optionally with a due date (YYYY-MM-DD).")
async def todo_add(
    ctx: ToolContext, text: str = Field(min_length=1, max_length=500), due: date | None = None
) -> Todo:
    def write() -> Todo:
        path = _todo_path(ctx)
        todos = read_todos(path)
        clean = " ".join(text.split()).replace("<!--", "").replace("-->", "")
        todo = Todo(
            id=_new_todo_id({t.id for t in todos}),
            text=clean,
            done=False,
            due=due.isoformat() if due else None,
        )
        existing = path.read_text(encoding="utf-8") if path.exists() else "# Todos\n\n"
        _save(path, existing.rstrip("\n") + "\n" + render_todo(todo) + "\n")
        return todo

    async with _lock:
        return await asyncio.to_thread(write)


@server.tool(tier=Tier.SAFE, description="Mark a todo as done by its id (from notes.todo_list).")
async def todo_complete(ctx: ToolContext, id: str) -> Todo:
    def write() -> Todo:
        path = _todo_path(ctx)
        read_todos(path)  # assigns ids to hand-written lines first
        lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
        for index, line in enumerate(lines):
            match = _TODO.match(line)
            if match and match["id"] == id:
                todo = Todo(id=id, text=match["text"].strip(), done=True, due=match["due"])
                lines[index] = match["indent"] + render_todo(todo)
                _save(path, "\n".join(lines) + "\n")
                return todo
        raise ToolError("not_found", f"No todo with id {id!r}")

    async with _lock:
        return await asyncio.to_thread(write)


if __name__ == "__main__":
    server.run()
