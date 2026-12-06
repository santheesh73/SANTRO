"""Black-box contract harness: run any ASGI app on a real loopback port and drive it with
``httpx`` (REST) and ``websockets`` (events), exactly like the app would.

The same harness serves the mock server (P0) and the real core (P1+), so one suite checks both.
"""

from __future__ import annotations

import asyncio
import contextlib
import importlib.util
import json
import sys
import threading
import time
from collections.abc import AsyncIterator, Callable, Coroutine, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from types import ModuleType
from typing import Any, TypeVar

import httpx
import uvicorn
import websockets
from websockets.asyncio.client import ClientConnection

from santro.api.schemas import API_PREFIX, AnyEvent, parse_event

REPO_ROOT = Path(__file__).resolve().parents[3]


def load_script(name: str) -> ModuleType:
    """Import ``scripts/<name>.py`` as a module (scripts/ is not a package)."""
    module_name = f"santro_scripts_{name}"
    if module_name in sys.modules:
        return sys.modules[module_name]
    path = REPO_ROOT / "scripts" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(module_name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


T = TypeVar("T")


class LiveServer:
    """uvicorn on ``127.0.0.1:<free port>`` in a background thread."""

    def __init__(self, app: Any) -> None:
        self.app = app
        self._server = uvicorn.Server(
            uvicorn.Config(app, host="127.0.0.1", port=0, log_level="warning", lifespan="on")
        )
        self._error: BaseException | None = None
        self._thread = threading.Thread(target=self._run, daemon=True)
        self.port = 0

    def _run(self) -> None:
        try:
            self._server.run()
        except BaseException as exc:  # surfaced by __enter__
            self._error = exc
            raise

    async def in_core(self, coro: Coroutine[Any, Any, T]) -> T:
        """Await ``coro`` on the core's own event loop (uvicorn's thread).

        Core objects (tasks, locks, the bus) belong to that loop: starting a run or cancelling
        one from the test's loop is a cross-thread race.
        """
        loop = self._server.servers[0].get_loop()
        return await asyncio.wrap_future(asyncio.run_coroutine_threadsafe(coro, loop))

    def __enter__(self) -> LiveServer:
        self._thread.start()
        deadline = time.monotonic() + 30
        while not self._server.started:
            if not self._thread.is_alive():
                raise RuntimeError(f"server failed to start: {self._error!r}")
            if time.monotonic() > deadline:
                raise RuntimeError("server did not start within 30 s")
            time.sleep(0.01)
        self.port = self._server.servers[0].sockets[0].getsockname()[1]
        return self

    def __exit__(self, *_exc: object) -> None:
        self._server.should_exit = True
        self._thread.join(timeout=10)

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}{API_PREFIX}"

    def ws_url(self, token: str) -> str:
        return f"ws://127.0.0.1:{self.port}{API_PREFIX}/events?token={token}"


@dataclass
class EventStream:
    """Collects every event from one WebSocket connection, validated against the contract."""

    ws: ClientConnection
    events: list[AnyEvent] = field(default_factory=list)
    raw: list[dict[str, Any]] = field(default_factory=list)
    _new: asyncio.Event = field(default_factory=asyncio.Event)
    closed_code: int | None = None

    async def pump(self) -> None:
        try:
            async for message in self.ws:
                self.raw.append(json.loads(message))
                self.events.append(parse_event(message))  # raises if off-contract
                self._new.set()
        except websockets.ConnectionClosed as exc:
            self.closed_code = exc.rcvd.code if exc.rcvd else None
        finally:
            # A clean close (1000/1001) ends ``async for`` without raising.
            self.closed_code = self.closed_code or self.ws.close_code
            self._new.set()

    def of_type(self, *types: str) -> list[AnyEvent]:
        return [e for e in self.events if e.type in types]

    def for_run(self, run_id: str) -> list[AnyEvent]:
        return [
            e
            for e in self.events
            if getattr(e.data, "run_id", None) == run_id or _nested_run_id(e) == run_id
        ]

    async def wait_for(
        self, predicate: Callable[[AnyEvent], bool], timeout: float = 10.0
    ) -> AnyEvent:
        deadline = time.monotonic() + timeout
        seen = 0
        while True:
            for event in self.events[seen:]:
                if predicate(event):
                    return event
            seen = len(self.events)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                types = [e.type for e in self.events]
                raise TimeoutError(f"event not received; got {types}")
            self._new.clear()
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._new.wait(), remaining)

    async def wait_type(self, type_: str, timeout: float = 10.0, **match: Any) -> AnyEvent:
        def predicate(event: AnyEvent) -> bool:
            if event.type != type_:
                return False
            data = event.data.model_dump()
            return all(data.get(k) == v for k, v in match.items())

        return await self.wait_for(predicate, timeout)

    async def run_finished(self, run_id: str, timeout: float = 10.0) -> AnyEvent:
        return await self.wait_type("run.finished", timeout, run_id=run_id)


def _nested_run_id(event: AnyEvent) -> str | None:
    approval = getattr(event.data, "approval", None)
    if approval is not None:
        return str(approval.run_id)
    return None


RUN_BODY_TYPES = frozenset(
    {
        "agent.step",
        "tool.started",
        "tool.finished",
        "approval.requested",
        "approval.resolved",
        "assistant.token",
    }
)


def assert_run_ordering(events: list[AnyEvent]) -> None:
    """Contract §5 run ordering guarantee, for the events of a single run."""
    types = [e.type for e in events]
    assert types, "no events for run"
    assert types[0] == "run.started", types
    assert types[-1] == "run.finished", types
    assert types.count("run.started") == 1, types
    assert types.count("run.finished") == 1, types
    assert types.count("assistant.done") <= 1, types
    body = types[1:-1]
    if "assistant.done" in body:
        assert body[-1] == "assistant.done", f"assistant.done must come last before finish: {types}"
        body = body[:-1]
    assert set(body) <= RUN_BODY_TYPES, types
    finished = events[-1]
    status = finished.data.model_dump()["status"]
    if "assistant.token" in types:
        assert "assistant.done" in types, "a reply was streamed but assistant.done is missing"
    if status == "succeeded":
        assert "assistant.done" in types, types


@dataclass
class ContractClient:
    """REST client + helpers bound to one live server."""

    server: LiveServer
    token: str
    http: httpx.AsyncClient

    async def get(self, path: str, **kw: Any) -> httpx.Response:
        return await self.http.get(path, **kw)

    async def post(self, path: str, **kw: Any) -> httpx.Response:
        return await self.http.post(path, **kw)

    async def patch(self, path: str, **kw: Any) -> httpx.Response:
        return await self.http.patch(path, **kw)

    async def put(self, path: str, **kw: Any) -> httpx.Response:
        return await self.http.put(path, **kw)

    async def delete(self, path: str, **kw: Any) -> httpx.Response:
        return await self.http.delete(path, **kw)

    async def new_session(self, **body: Any) -> dict[str, Any]:
        response = await self.post("/sessions", json=body)
        assert response.status_code == 201, response.text
        return dict(response.json())

    async def send(self, session_id: str, content: str, **body: Any) -> dict[str, Any]:
        response = await self.post(
            f"/sessions/{session_id}/messages", json={"content": content, **body}
        )
        assert response.status_code == 202, response.text
        return dict(response.json())

    @contextlib.asynccontextmanager
    async def events(self, token: str | None = None) -> AsyncIterator[EventStream]:
        async with websockets.connect(self.server.ws_url(token or self.token)) as ws:
            stream = EventStream(ws)
            task = asyncio.create_task(stream.pump())
            try:
                await stream.wait_type("hello")
                yield stream
            finally:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task


@contextlib.contextmanager
def serve(app: Any) -> Iterator[LiveServer]:
    with LiveServer(app) as server:
        yield server
