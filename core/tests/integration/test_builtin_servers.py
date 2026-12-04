"""P5/P6 acceptance: the built-in tool servers run under a real core.

They are discovered and listed in ``/tools`` with the right tiers. A ``dangerous`` ``fs.delete``
waits for approval and then moves the file to the trash, and reads run without asking.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

import httpx
import pytest

from santro.app import CoreOptions, create_app
from santro.brain.fake_llm import FakeLLM, FakeTurn
from tests.contract.harness import ContractClient, assert_run_ordering, serve

BUILTIN = ("fs", "shell", "browser", "github", "google")

EXPECTED_TIERS = {
    "fs.search": ("read", False),
    "fs.read": ("read", True),
    "fs.list": ("read", False),
    "fs.write": ("write", False),
    "fs.move": ("write", False),
    "fs.delete": ("dangerous", False),
    "shell.run": ("dangerous", True),
    "browser.open": ("safe", False),
    "browser.read_page": ("read", True),
    "browser.search": ("read", True),
    "browser.click": ("safe", False),
    "browser.fill": ("safe", False),
    "browser.submit": ("write", False),
    "browser.screenshot": ("read", False),
    "github.repos": ("read", False),
    "github.issues": ("read", True),
    "github.pulls": ("read", True),
    "github.ci_status": ("read", False),
    "github.ci_logs": ("read", True),
    "github.comment": ("write", False),
    "github.create_issue": ("write", False),
    "google.search_email": ("read", True),
    "google.read_email": ("read", True),
    "google.draft_email": ("safe", False),
    "google.send_email": ("write", False),
    "google.list_events": ("read", True),
    "google.create_event": ("write", False),
}


@pytest.fixture
def documents(tmp_path: Path) -> Path:
    folder = tmp_path / "Documents"
    folder.mkdir()
    (folder / "old-draft.txt").write_text("delete me")
    (tmp_path / "santro.toml").write_text(f"[fs]\nallowed_roots = [{str(folder)!r}]\n")
    return folder


@pytest.fixture
def open_core(
    tmp_path: Path, documents: Path, monkeypatch: pytest.MonkeyPatch
) -> Callable[..., Any]:
    monkeypatch.delenv("SANTRO_TOOL_SERVERS")  # discover the real built-in servers

    @contextlib.asynccontextmanager
    async def opener(fake: FakeLLM) -> AsyncIterator[ContractClient]:
        app = create_app(
            CoreOptions(home=tmp_path, fake_llm=fake, ingest=False, configure_logs=False)
        )
        with serve(app) as live:
            registry = app.state.services.registry
            for _ in range(600):  # the registry runs in the server's loop: poll, don't await
                if all(registry.state.get(name) == "ready" for name in BUILTIN):
                    break
                await asyncio.sleep(0.05)
            assert all(registry.state.get(n) == "ready" for n in BUILTIN), registry.state
            token = (tmp_path / "auth_token").read_text().strip()
            async with httpx.AsyncClient(
                base_url=live.base_url, headers={"Authorization": f"Bearer {token}"}, timeout=15
            ) as http:
                yield ContractClient(server=live, token=token, http=http)

    return opener


async def test_builtin_servers_are_listed_with_tiers(open_core: Callable[..., Any]) -> None:
    async with open_core(FakeLLM()) as api:
        tools = {t["name"]: t for t in (await api.get("/tools")).json()}
    listed = {
        name: (tool["tier"], tool["untrusted_output"])
        for name, tool in tools.items()
        if tool["server"] in BUILTIN
    }
    assert listed == EXPECTED_TIERS
    assert not any(name.startswith("echo.") for name in tools), "the P4 echo tool is gone"
    assert tools["shell.run"]["input_schema"]["properties"]["argv"]["type"] == "array"


async def test_fs_delete_needs_approval_then_goes_to_trash(
    open_core: Callable[..., Any], documents: Path, tmp_path: Path
) -> None:
    fake = FakeLLM()
    fake.push(
        FakeTurn(tool_calls=[("fs__list", {"path": str(documents)})]),
        FakeTurn(tool_calls=[("fs__delete", {"path": "old-draft.txt"})]),
        FakeTurn(text="Moved it to the trash."),
    )
    async with open_core(fake) as api, api.events() as stream:
        session = await api.new_session()
        accepted = await api.send(session["id"], "delete my old draft", mode="agent")
        run_id = str(accepted["run_id"])
        approval = (await stream.wait_type("approval.requested")).data.model_dump()["approval"]
        assert (approval["tool"], approval["tier"]) == ("fs.delete", "dangerous")
        assert (documents / "old-draft.txt").exists(), "nothing happens before approval"
        await api.post(f"/approvals/{approval['id']}", json={"decision": "approve"})
        await stream.run_finished(run_id, timeout=30)
        events = stream.for_run(run_id)
    assert_run_ordering(events)
    finished = {
        e.data.model_dump()["action"]["tool"]: e.data.model_dump()["action"]
        for e in events
        if e.type == "tool.finished"
    }
    assert finished["fs.list"]["status"] == "succeeded"
    assert finished["fs.delete"]["status"] == "succeeded"
    assert not (documents / "old-draft.txt").exists()
    trashed = list((tmp_path / "trash").iterdir())
    assert [p.name.endswith("_old-draft.txt") for p in trashed] == [True]
    assert trashed[0].read_text() == "delete me"
