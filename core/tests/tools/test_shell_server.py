"""The ``shell`` tool server: allow-list, no shell, cwd containment, timeout and truncation."""

from __future__ import annotations

import sys
import time
from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from santro.tools.sandbox import program_allowed
from santro.tools.sdk import Tier, ToolError
from santro.tools.sdk.server import TestingClient
from santro.tools.servers.shell_server import OUTPUT_LIMIT
from santro.tools.servers.shell_server import server as shell
from tests.tools.test_fs_server import settings_with


@pytest.fixture
def root(tmp_path: Path) -> Path:
    folder = tmp_path / "work"
    (folder / "repo").mkdir(parents=True)
    return folder


@pytest.fixture
async def client(tmp_path: Path, root: Path) -> AsyncIterator[TestingClient]:
    home = tmp_path / "home"
    settings = settings_with(
        home, fs={"allowed_roots": [str(root)]}, shell={"allowlist": ["python", "git"]}
    )
    c = shell.testing_client(home=home, settings=settings)
    yield c
    await c.aclose()


def py(code: str) -> list[str]:
    return ["python", "-c", code]


def test_tier() -> None:
    (run,) = shell.definitions()
    assert (run.name, run.tier, run.untrusted_output) == ("run", Tier.DANGEROUS, True)


def test_program_allowed() -> None:
    allow = ["git", "python"]
    assert program_allowed("git", allow)
    for bad in ("rm", "/usr/bin/git", "./git", "..", "", "bin\\git", "git; rm"):
        assert not program_allowed(bad, allow)
    if sys.platform == "win32":
        assert program_allowed("GIT.EXE", allow)


async def test_runs_in_cwd_and_returns_output(client: TestingClient, root: Path) -> None:
    result = await client.call(
        "run", argv=py("import os,sys; print(os.getcwd()); sys.exit(3)"), cwd="repo"
    )
    assert result.exit_code == 3 and not result.timed_out and not result.truncated
    assert Path(result.stdout.strip()).resolve() == (root / "repo").resolve()
    default = await client.call("run", argv=py("import os; print(os.getcwd())"))
    assert Path(default.stdout.strip()).resolve() == root.resolve()


async def test_not_allowlisted(client: TestingClient) -> None:
    for argv in (["rm", "-rf", "/"], ["/usr/bin/python", "-V"], ["sh", "-c", "echo hi"]):
        with pytest.raises(ToolError) as excinfo:
            await client.call("run", argv=argv)
        assert excinfo.value.code == "permission"
        assert "allow-list" in excinfo.value.message


async def test_shell_metacharacters_are_literal(client: TestingClient, root: Path) -> None:
    marker = root / "pwned"
    argv = [
        *py("import sys; print(sys.argv[1:])"),
        "; touch pwned",
        "&& echo hi",
        "$(touch pwned)",
        "| cat",
    ]
    result = await client.call("run", argv=argv)
    assert "'; touch pwned'" in result.stdout and "'$(touch pwned)'" in result.stdout
    assert not marker.exists()


async def test_cwd_must_stay_inside_roots(client: TestingClient, tmp_path: Path) -> None:
    for cwd in ("..", str(tmp_path), "/"):
        with pytest.raises(ToolError) as excinfo:
            await client.call("run", argv=py("print(1)"), cwd=cwd)
        assert excinfo.value.code == "permission"
    with pytest.raises(ToolError) as excinfo:
        await client.call("run", argv=py("print(1)"), cwd="missing")
    assert excinfo.value.code == "not_found"


async def test_timeout_kills_the_process_tree(client: TestingClient, root: Path) -> None:
    # The child spawns a grandchild that would write a file after 3 s; both must die.
    code = (
        "import subprocess, sys, time;"
        "subprocess.Popen([sys.executable, '-c', "
        '\'import time; time.sleep(3); open("late.txt", "w").write("x")\']);'
        "print('started', flush=True); time.sleep(30)"
    )
    started = time.monotonic()
    result = await client.call("run", argv=py(code), timeout_s=1)
    assert result.timed_out and time.monotonic() - started < 10
    assert "started" in result.stdout
    time.sleep(3.5)
    assert not (root / "late.txt").exists()


async def test_output_is_truncated(client: TestingClient) -> None:
    result = await client.call(
        "run", argv=py("print('A' * 20000 + 'END'); import sys; sys.stderr.write('e' * 10)")
    )
    assert result.truncated and len(result.stdout) < OUTPUT_LIMIT + 100
    assert result.stdout.startswith("AAAA") and result.stdout.rstrip().endswith("END")
    assert "chars omitted" in result.stdout and result.stderr == "e" * 10


async def test_missing_program(tmp_path: Path, root: Path) -> None:
    home = tmp_path / "home"
    settings = settings_with(
        home, fs={"allowed_roots": [str(root)]}, shell={"allowlist": ["santro-no-such-tool"]}
    )
    client = shell.testing_client(home=home, settings=settings)
    with pytest.raises(ToolError) as excinfo:
        await client.call("run", argv=["santro-no-such-tool"])
    assert excinfo.value.code == "not_found"
