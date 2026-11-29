"""The CLI and the Telegram bot against the mock server (contract §11), over real HTTP/WS."""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import httpx
import pytest

from tests.contract.conftest import make_mock_app, mock_server
from tests.contract.harness import LiveServer, serve

TOKEN = str(mock_server.DEV_TOKEN)


@pytest.fixture
def mock(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[LiveServer]:
    with serve(make_mock_app(tmp_path)) as server:
        monkeypatch.setenv("SANTRO_CORE_URL", f"http://127.0.0.1:{server.port}")
        monkeypatch.setenv("SANTRO_TOKEN", TOKEN)
        yield server


@pytest.fixture
async def rest(mock: LiveServer) -> AsyncIterator[httpx.AsyncClient]:
    """Plain REST access to the mock, to set things up the way the app would."""
    headers = {"Authorization": f"Bearer {TOKEN}"}
    async with httpx.AsyncClient(base_url=mock.base_url, headers=headers, timeout=10) as http:
        yield http


def sync_rest(mock: LiveServer) -> httpx.Client:
    return httpx.Client(
        base_url=mock.base_url, headers={"Authorization": f"Bearer {TOKEN}"}, timeout=10
    )
