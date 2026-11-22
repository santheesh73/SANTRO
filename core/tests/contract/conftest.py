"""Contract-suite fixtures.

``target`` is parametrized over the servers that must honour the contract. P0 has the mock only;
P1 adds the real core with the fake LLM.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable, Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest

from tests.contract.harness import ContractClient, LiveServer, load_script, serve

mock_server = load_script("mock_server")

TARGETS = ["mock"]


def make_mock_app(home: Path, **overrides: Any) -> Any:
    config = mock_server.MockConfig(home=home, speed=0.02, approval_ttl_s=5.0)
    for key, value in overrides.items():
        setattr(config, key, value)
    return mock_server.create_mock_app(config)


@pytest.fixture(params=TARGETS)
def target(request: pytest.FixtureRequest) -> str:
    return str(request.param)


@pytest.fixture
def live(target: str, tmp_path: Path) -> Iterator[LiveServer]:
    if target == "mock":
        app = make_mock_app(tmp_path)
    else:  # pragma: no cover - added in P1
        raise AssertionError(target)
    with serve(app) as server:
        yield server


@pytest.fixture
def token(target: str) -> str:
    return str(mock_server.DEV_TOKEN)


@pytest.fixture
async def api(live: LiveServer, token: str) -> AsyncIterator[ContractClient]:
    headers = {"Authorization": f"Bearer {token}"}
    async with httpx.AsyncClient(base_url=live.base_url, headers=headers, timeout=10) as http:
        yield ContractClient(server=live, token=token, http=http)


@pytest.fixture
def mock_app_factory(tmp_path: Path) -> Callable[..., Any]:
    """Build a mock app with custom config (TTL, idle timeout…) for scenario tests."""

    def factory(**overrides: Any) -> Any:
        return make_mock_app(tmp_path, **overrides)

    return factory
