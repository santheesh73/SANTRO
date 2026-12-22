"""The ``fs`` tool server: containment, extraction, write/move and delete-to-trash."""

from __future__ import annotations

import os
import sys
from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from santro.api.schemas import Settings
from santro.config.paths import get_paths
from santro.config.settings import SettingsStore
from santro.tools.sdk import Tier, ToolError
from santro.tools.sdk.server import TestingClient
from santro.tools.servers.fs_server import server as fs
from tests.files import minimal_pdf


def settings_with(home: Path, **sections: object) -> Settings:
    base = SettingsStore(get_paths(home), environ={}).load()
    data = base.model_dump()
    for section, values in sections.items():
        data[section] = values
    return Settings.model_validate(data)


@pytest.fixture
def root(tmp_path: Path) -> Path:
    folder = tmp_path / "Documents"
    (folder / "projects" / "santro").mkdir(parents=True)
    (folder / "projects" / "santro" / "notes.md").write_bytes(b"# Plan\nship the fs server\n")
    (folder / "taxes-2026.txt").write_bytes(b"refund expected in march\n")
    (folder / "node_modules").mkdir()
    (folder / "node_modules" / "taxes-dep.txt").write_text("skip me")
    return folder


@pytest.fixture
async def client(tmp_path: Path, root: Path) -> AsyncIterator[TestingClient]:
    home = tmp_path / "home"
    settings = settings_with(home, fs={"allowed_roots": [str(root), str(tmp_path / "missing")]})
    c = fs.testing_client(home=home, settings=settings)
    yield c
    await c.aclose()


def test_tiers() -> None:
    tiers = {d.name: (d.tier, d.untrusted_output) for d in fs.definitions()}
    assert tiers == {
        "search": (Tier.READ, False),
        "read": (Tier.READ, True),
        "list": (Tier.READ, False),
        "write": (Tier.WRITE, False),
        "move": (Tier.WRITE, False),
        "delete": (Tier.DANGEROUS, False),
    }


async def test_list_roots_and_folders(client: TestingClient, root: Path) -> None:
    roots = await client.call("list")
    assert [r.path for r in roots] == [str(root.resolve())]  # missing roots are skipped
    entries = await client.call("list", path=str(root))
    assert [(e.name, e.type) for e in entries] == [
        ("node_modules", "dir"),
        ("projects", "dir"),
        ("taxes-2026.txt", "file"),
    ]
    relative = await client.call("list", path="projects/santro")
    assert [e.name for e in relative] == ["notes.md"]


async def test_search_by_name_glob_and_content(client: TestingClient) -> None:
    hits = await client.call("search", query="taxes")
    assert [h.name for h in hits] == ["taxes-2026.txt"]  # node_modules skipped
    assert [h.name for h in await client.call("search", query="*.md")] == ["notes.md"]
    content = await client.call("search", query="ship the fs", content=True)
    assert [h.name for h in content] == ["notes.md"]
    assert "ship the fs server" not in content[0].model_dump_json(), "text comes from fs.read"
    scoped = await client.call("search", query="notes", folder="projects")
    assert [h.name for h in scoped] == ["notes.md"]


async def test_read_text_pdf_docx_and_limits(client: TestingClient, root: Path) -> None:
    import docx

    text = await client.call("read", path=str(root / "taxes-2026.txt"))
    assert text.content == "refund expected in march\n" and not text.truncated
    (root / "budget.pdf").write_bytes(minimal_pdf("Travel budget is 4200 dollars"))
    pdf = await client.call("read", path="budget.pdf")
    assert "Travel budget is 4200 dollars" in pdf.content
    document = docx.Document()
    document.add_paragraph("Visa appointment on the 14th")
    document.save(str(root / "visa.docx"))
    assert "Visa appointment" in (await client.call("read", path="visa.docx")).content

    (root / "long.txt").write_text("x" * 500)
    cut = await client.call("read", path="long.txt", max_chars=100)
    assert (len(cut.content), cut.truncated, cut.size) == (100, True, 500)

    (root / "blob.bin").write_bytes(b"\x00\x01\x02" * 10)
    with pytest.raises(ToolError, match="binary"):
        await client.call("read", path="blob.bin")
    with pytest.raises(ToolError) as missing:
        await client.call("read", path="nope.txt")
    assert missing.value.code == "not_found"


@pytest.mark.parametrize(
    "path",
    ["../outside.txt", "projects/../../outside.txt", "/etc/hosts", "~/.ssh/id_rsa"],
)
async def test_paths_outside_roots_are_refused(
    client: TestingClient, tmp_path: Path, path: str
) -> None:
    (tmp_path / "outside.txt").write_text("secret")
    with pytest.raises(ToolError) as excinfo:
        await client.call("read", path=path)
    assert excinfo.value.code == "permission"


@pytest.mark.skipif(sys.platform == "win32", reason="symlinks need privileges on Windows")
async def test_symlinks_cannot_escape(client: TestingClient, root: Path, tmp_path: Path) -> None:
    secret = tmp_path / "secret"
    secret.mkdir()
    (secret / "key.txt").write_text("hunter2")
    os.symlink(secret, root / "escape")
    os.symlink(secret / "key.txt", root / "key-link.txt")
    for path in ("escape/key.txt", "key-link.txt"):
        with pytest.raises(ToolError) as excinfo:
            await client.call("read", path=path)
        assert excinfo.value.code == "permission"
    with pytest.raises(ToolError) as excinfo:
        await client.call("write", path="escape/new.txt", content="x")
    assert excinfo.value.code == "permission"
    assert not (secret / "new.txt").exists()
    # Search never follows links out of the roots.
    assert await client.call("search", query="key") == []


async def test_write_overwrite_and_nul(client: TestingClient, root: Path) -> None:
    written = await client.call("write", path="drafts/todo.md", content="- ship P5\n")
    assert written.bytes == 10 and (root / "drafts" / "todo.md").read_text() == "- ship P5\n"
    with pytest.raises(ToolError, match="already exists"):
        await client.call("write", path="drafts/todo.md", content="again")
    await client.call("write", path="drafts/todo.md", content="again", overwrite=True)
    assert (root / "drafts" / "todo.md").read_text() == "again"
    with pytest.raises(ToolError) as excinfo:
        await client.call("write", path="bad\x00name.txt", content="x")
    assert excinfo.value.code == "invalid_args"


async def test_move_and_rename(client: TestingClient, root: Path) -> None:
    moved = await client.call("move", source="taxes-2026.txt", destination="projects")
    assert Path(moved.destination) == (root / "projects" / "taxes-2026.txt").resolve()
    assert not (root / "taxes-2026.txt").exists()
    await client.call("move", source="projects/taxes-2026.txt", destination="archive/t.txt")
    assert (root / "archive" / "t.txt").read_text() == "refund expected in march\n"
    with pytest.raises(ToolError, match="already exists"):
        await client.call("move", source="projects/santro/notes.md", destination="archive/t.txt")
    with pytest.raises(ToolError) as excinfo:
        await client.call("move", source=str(root), destination="projects/root")
    assert excinfo.value.code == "permission"
    with pytest.raises(ToolError) as excinfo:
        await client.call("move", source="archive/t.txt", destination="../t.txt")
    assert excinfo.value.code == "permission"


async def test_delete_moves_to_trash(client: TestingClient, root: Path) -> None:
    result = await client.call("delete", path="projects/santro")
    trash = Path(result.destination)
    assert not (root / "projects" / "santro").exists()
    assert trash.parent == client.ctx.home / "trash" and trash.name.endswith("_santro")
    assert (trash / "notes.md").read_text().startswith("# Plan")
    with pytest.raises(ToolError) as excinfo:
        await client.call("delete", path=str(root))
    assert excinfo.value.code == "permission"


async def test_no_roots_configured(tmp_path: Path) -> None:
    home = tmp_path / "home"
    client = fs.testing_client(home=home, settings=settings_with(home, fs={"allowed_roots": []}))
    assert await client.call("list") == []
    with pytest.raises(ToolError, match="allowed_roots"):
        await client.call("read", path="anything.txt")
