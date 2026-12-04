"""Shared fixtures: every test runs against a throwaway ``SANTRO_HOME``."""

from __future__ import annotations

import sys
from collections.abc import Iterator
from pathlib import Path

import keyring
import pytest
import structlog
from keyring.backend import KeyringBackend
from keyring.errors import PasswordDeleteError

from santro.config.paths import SantroPaths, get_paths
from santro.tools.registry import ServerSpec

LAB_SERVER = Path(__file__).parent / "tools" / "servers" / "lab_server.py"


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Never touch the developer's real ``~/.santro``; drop ambient SANTRO__* overrides."""
    monkeypatch.setenv("SANTRO_HOME", str(tmp_path))
    monkeypatch.setenv("SANTRO_TOOL_SERVERS", "")  # cores in tests spawn no tool servers by default
    monkeypatch.setenv("SANTRO_VOICE_AUTOSTART", "0")  # …and no voice process
    monkeypatch.setenv("SANTRO_PROACTIVE", "0")  # …and no background scheduler
    import os

    for name in list(os.environ):
        if name.startswith("SANTRO__"):
            monkeypatch.delenv(name)


class MemoryKeyring(KeyringBackend):
    """In-memory keyring: tests never read or write the developer's real OS keyring."""

    priority = 1  # type: ignore[assignment]

    def __init__(self) -> None:
        super().__init__()
        self.entries: dict[tuple[str, str], str] = {}

    def get_password(self, service: str, username: str) -> str | None:
        return self.entries.get((service, username))

    def set_password(self, service: str, username: str, password: str) -> None:
        self.entries[(service, username)] = password

    def delete_password(self, service: str, username: str) -> None:
        if self.entries.pop((service, username), None) is None:
            raise PasswordDeleteError(username)


@pytest.fixture(autouse=True)
def memory_keyring() -> Iterator[MemoryKeyring]:
    previous = keyring.get_keyring()
    backend = MemoryKeyring()
    keyring.set_keyring(backend)
    try:
        yield backend
    finally:
        keyring.set_keyring(previous)


@pytest.fixture
def paths(tmp_path: Path) -> SantroPaths:
    return get_paths(tmp_path).ensure()


@pytest.fixture
def lab_spec() -> ServerSpec:
    """The lab MCP test server (tests/tools/servers/lab_server.py)."""
    return ServerSpec("lab", [sys.executable, str(LAB_SERVER)])


@pytest.fixture(autouse=True, scope="session")
def _plain_tracebacks_in_unconfigured_logs() -> None:
    """Cores built with ``configure_logs=False`` use structlog's defaults; with Rich installed
    those render every local of every frame, which takes seconds per exception. Keep the
    defaults but use plain tracebacks (as ``configure_logging`` does)."""
    processors = list(structlog.get_config()["processors"])
    if processors and isinstance(processors[-1], structlog.dev.ConsoleRenderer):
        processors[-1] = structlog.dev.ConsoleRenderer(
            exception_formatter=structlog.dev.plain_traceback
        )
        structlog.configure(processors=processors)
