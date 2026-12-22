"""The MCP tool-server registry against a real subprocess (tests/tools/servers/lab_server.py)."""

from __future__ import annotations

import asyncio
import sys
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest

import santro.tools.registry as registry_module
from santro.api.errors import SantroError
from santro.config.paths import SantroPaths
from santro.storage import Database, open_database
from santro.tools.catalog import ToolCatalog
from santro.tools.registry import ServerSpec, ToolRegistry, discover_servers, result_text
from santro.tools.types import ToolArgsError


@pytest.fixture
async def db(paths: SantroPaths) -> AsyncIterator[Database]:
    database = await open_database(paths.db)
    yield database
    await database.close()


@pytest.fixture
async def lab(
    db: Database, lab_spec: ServerSpec, paths: SantroPaths, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[tuple[ToolRegistry, ToolCatalog]]:
    monkeypatch.setattr(registry_module, "BACKOFF_START_S", 0.1)
    catalog = ToolCatalog(db)
    registry = ToolRegistry(catalog, [lab_spec], env={"SANTRO_HOME": str(paths.home)})
    await registry.start()
    await registry.wait_ready()
    assert registry.state["lab"] == "ready", registry.state
    yield registry, catalog
    await registry.stop()


async def wait_until(predicate: object, timeout: float = 20.0) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while not predicate():  # type: ignore[operator]
        if asyncio.get_running_loop().time() > deadline:
            raise TimeoutError("condition not reached")
        await asyncio.sleep(0.05)


async def test_tools_are_published_with_their_tiers(
    lab: tuple[ToolRegistry, ToolCatalog],
) -> None:
    registry, catalog = lab
    tools = {t.name: t for t in catalog.list()}
    assert {"lab.echo", "lab.page", "lab.run", "lab.note", "lab.crash"} <= set(tools)
    assert tools["lab.run"].tier == "dangerous"
    assert tools["lab.note"].tier == "write"
    assert tools["lab.page"].untrusted_output is True
    assert registry.spec("lab.visit").sends == ("url",)  # type: ignore[union-attr]
    assert registry.spec("lab.page").sends == ()  # type: ignore[union-attr]
    assert tools["lab.echo"].input_schema["required"] == ["text"]
    assert registry.spec("lab.slow") is not None and registry.spec("lab.slow").timeout_s == 0.5  # type: ignore[union-attr]


async def test_invoke_validate_and_errors(lab: tuple[ToolRegistry, ToolCatalog]) -> None:
    registry, _ = lab
    assert (await registry.invoke("lab.echo", {"text": "hello"})).content == "hello"
    assert registry.validate("lab.echo", {"text": "x"}) == {"text": "x"}
    with pytest.raises(ToolArgsError, match="text"):
        registry.validate("lab.echo", {})
    with pytest.raises(ToolArgsError, match="Unknown tool"):
        registry.validate("lab.nope", {})
    with pytest.raises(SantroError) as excinfo:
        await registry.invoke("lab.oops", {})
    assert (excinfo.value.code, excinfo.value.message) == ("permission", "lab says no")
    with pytest.raises(SantroError) as excinfo:
        await registry.invoke("lab.boom", {})
    assert excinfo.value.code == "internal" and "secret internals" not in excinfo.value.message
    with pytest.raises(SantroError) as excinfo:
        await registry.invoke("lab.slow", {})
    assert excinfo.value.code == "timeout"
    with pytest.raises(SantroError) as excinfo:
        await registry.invoke("other.tool", {})
    assert excinfo.value.code == "unavailable"


async def test_crash_mid_call_restarts_the_server(lab: tuple[ToolRegistry, ToolCatalog]) -> None:
    registry, catalog = lab
    with pytest.raises(SantroError) as excinfo:
        await registry.invoke("lab.crash", {})
    assert excinfo.value.code == "unavailable" and "stopped" in excinfo.value.message
    await wait_until(lambda: registry.restarts["lab"] >= 1 and registry.state["lab"] == "ready")
    assert "lab.echo" in {t.name for t in catalog.list()}
    assert (await registry.invoke("lab.echo", {"text": "back"})).content == "back"


async def test_a_crash_loop_is_slowed_down(
    lab: tuple[ToolRegistry, ToolCatalog], monkeypatch: pytest.MonkeyPatch
) -> None:
    registry, _catalog = lab
    waits: list[float] = []

    class Log:
        def info(self, *_args: object, **_fields: object) -> None: ...

        def warning(self, event: str, **fields: Any) -> None:
            if event == "tools.server_restarting":
                waits.append(fields["in_s"])

    monkeypatch.setattr(registry_module, "log", Log())

    async def crash(times: int) -> None:
        with pytest.raises(SantroError):
            await registry.invoke("lab.crash", {})
        await wait_until(
            lambda: registry.restarts["lab"] == times and registry.state["lab"] == "ready"
        )

    await crash(1)
    await crash(2)
    monkeypatch.setattr(registry_module, "STABLE_UPTIME_S", 0.0)  # from here on it ran long enough
    await crash(3)
    assert waits == [0.1, 0.2, 0.1]


async def test_silent_death_is_caught_by_health_checks(
    db: Database, lab_spec: ServerSpec, paths: SantroPaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(registry_module, "BACKOFF_START_S", 0.1)
    monkeypatch.setattr(registry_module, "PING_TIMEOUT_S", 1.0)
    registry = ToolRegistry(
        ToolCatalog(db),
        [lab_spec],
        env={"SANTRO_HOME": str(paths.home)},
        health_interval_s=0.3,
    )
    await registry.start()
    await registry.wait_ready()
    try:
        assert (await registry.invoke("lab.die_soon", {})).content == "bye"
        await wait_until(lambda: registry.restarts["lab"] >= 1 and registry.state["lab"] == "ready")
        assert (await registry.invoke("lab.echo", {"text": "alive"})).content == "alive"
    finally:
        await registry.stop()


async def test_unstartable_server_is_retried(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(registry_module, "BACKOFF_START_S", 0.05)
    monkeypatch.setattr(registry_module, "START_TIMEOUT_S", 5.0)
    bad = ServerSpec("bad", [sys.executable, "-c", "import sys; sys.exit(1)"])
    registry = ToolRegistry(ToolCatalog(db), [bad])
    await registry.start()
    await registry.wait_ready(10)
    assert registry.state["bad"] in ("down", "starting")
    assert registry.specs() == []
    await registry.stop()
    assert registry.state["bad"] == "stopped"


def test_discovery(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pkg = tmp_path / "fakepkg"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("")
    (pkg / "notes_server.py").write_text("")
    (pkg / "_private_server.py").write_text("")
    (pkg / "helpers.py").write_text("")
    monkeypatch.syspath_prepend(str(tmp_path))
    specs = discover_servers("fakepkg")
    assert [(s.name, s.command[1:]) for s in specs] == [("notes", ["-m", "fakepkg.notes_server"])]
    assert all(s.name != "example" for s in discover_servers())


def test_result_text_shapes() -> None:
    class Text:
        def __init__(self, text: str) -> None:
            self.text = text

    class Result:
        def __init__(self, structured: object, content: list[Text]) -> None:
            self.structured_content = structured
            self.content = content

    assert result_text(Result({"result": "plain"}, [])) == "plain"
    assert result_text(Result({"result": [1, 2]}, [])) == "[1, 2]"
    assert result_text(Result({"a": 1}, [])) == '{"a": 1}'
    assert result_text(Result(None, [Text("x"), Text("y")])) == "x\ny"
