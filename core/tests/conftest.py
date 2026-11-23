"""Shared fixtures: every test runs against a throwaway ``SANTRO_HOME``."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from santro.config.paths import SantroPaths, get_paths
from santro.tools.registry import ServerSpec

LAB_SERVER = Path(__file__).parent / "tools" / "servers" / "lab_server.py"


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Never touch the developer's real ``~/.santro``; drop ambient SANTRO__* overrides."""
    monkeypatch.setenv("SANTRO_HOME", str(tmp_path))
    monkeypatch.setenv("SANTRO_TOOL_SERVERS", "")  # cores in tests spawn no tool servers by default
    import os

    for name in list(os.environ):
        if name.startswith("SANTRO__"):
            monkeypatch.delenv(name)


@pytest.fixture
def paths(tmp_path: Path) -> SantroPaths:
    return get_paths(tmp_path).ensure()


@pytest.fixture
def lab_spec() -> ServerSpec:
    """The lab MCP test server (tests/tools/servers/lab_server.py)."""
    return ServerSpec("lab", [sys.executable, str(LAB_SERVER)])
