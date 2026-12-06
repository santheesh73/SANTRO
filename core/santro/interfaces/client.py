"""A small async client for the core's REST API and WebSocket (contract §4–§5).

The CLI and the Telegram bot use only this: they are API clients like the app and never import
the brain, memory or sessions. Models come from ``santro.api.schemas`` (the contract mirror).

The core is found at ``SANTRO_CORE_URL`` (default ``http://127.0.0.1:7777``) and the token is read
from ``SANTRO_TOKEN`` or ``SANTRO_HOME/auth_token``. The token goes in the ``Authorization``
header, and in the WebSocket URL only because contract §5 defines ``?token=`` there. It is never
logged.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, TypeVar
from urllib.parse import urlsplit

import httpx
import structlog
import websockets
from pydantic import BaseModel, TypeAdapter, ValidationError

from santro.api.schemas import (
    API_PREFIX,
    CONTRACT_HEADER,
    CONTRACT_VERSION,
    Approval,
    Health,
    KillResult,
    Message,
    Notification,
    Page,
    Session,
    Settings,
    VoiceModeInfo,
    VoiceStatus,
    parse_event,
)
from santro.api.schemas.events import AnyEvent
from santro.config import CoreEnv, get_paths

log = structlog.get_logger(__name__)

DEFAULT_URL = "http://127.0.0.1:7777"
PING_EVERY_S = 20.0
M = TypeVar("M", bound=BaseModel)

DecisionChannel = Literal["telegram", "cli"]
VoiceCommand = Literal["start", "stop", "mute", "unmute"]


class CoreError(Exception):
    """An API error (contract ``ApiError``), or the core not being reachable (``offline``)."""

    def __init__(self, code: str, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


def core_url() -> str:
    url = os.environ.get("SANTRO_CORE_URL", DEFAULT_URL).rstrip("/")
    host = urlsplit(url).hostname
    if host not in ("127.0.0.1", "localhost", "::1"):
        # Contract §0: the core listens on loopback only; refuse to send the token elsewhere.
        raise CoreError("invalid_args", f"SANTRO_CORE_URL must be a loopback address, not {host}")
    return url


def read_token(home: Path | None = None) -> str:
    """``SANTRO_TOKEN``, else ``SANTRO_HOME/auth_token`` (written by ``santro init``)."""
    if token := os.environ.get("SANTRO_TOKEN", "").strip():
        return token
    path = get_paths(home or CoreEnv().home).auth_token
    try:
        token = path.read_text(encoding="utf-8").strip()
    except OSError as exc:
        raise CoreError(
            "unauthorized", f"No auth token at {path}. Run `santro init` first."
        ) from exc
    if not token:
        raise CoreError("unauthorized", f"{path} is empty. Run `santro init` again.")
    return token


@dataclass
class Accepted:
    message: Message
    run_id: str


_ACCEPTED = TypeAdapter(dict[str, Any])
_MODES = TypeAdapter(list[VoiceModeInfo])


class CoreClient:
    """``async with CoreClient() as core: ...``"""

    def __init__(
        self,
        url: str | None = None,
        token: str | None = None,
        *,
        timeout_s: float = 15.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.url = (url or core_url()).rstrip("/")
        self._token = token if token is not None else read_token()
        self._http = httpx.AsyncClient(
            base_url=self.url + API_PREFIX,
            headers={"Authorization": f"Bearer {self._token}"},
            timeout=timeout_s,
            trust_env=False,  # loopback only: never through a proxy
            transport=transport,
        )

    async def __aenter__(self) -> CoreClient:
        return self

    async def __aexit__(self, *_exc: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        await self._http.aclose()

    # ------------------------------------------------------------------------- plumbing

    async def _request(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        try:
            response = await self._http.request(method, path, **kwargs)
        except httpx.TimeoutException as exc:
            raise CoreError("timeout", "Santro Core didn't answer in time.") from exc
        except httpx.HTTPError as exc:
            raise CoreError(
                "offline", f"Can't reach Santro Core at {self.url}. Is it running (`santro`)?"
            ) from exc
        if response.is_success:
            return response
        try:
            error = response.json()["error"]
            code, message = str(error["code"]), str(error["message"])
        except (ValueError, KeyError, TypeError):
            code, message = "internal", f"Santro Core answered {response.status_code}."
        raise CoreError(code, message, response.status_code)

    async def _get(self, path: str, model: type[M], **params: Any) -> M:
        clean = {k: v for k, v in params.items() if v is not None}
        response = await self._request("GET", path, params=clean)
        return model.model_validate_json(response.content)

    async def _post(self, path: str, model: type[M], body: dict[str, Any] | None = None) -> M:
        response = await self._request("POST", path, json=body)
        return model.model_validate_json(response.content)

    # ------------------------------------------------------------------------- REST

    async def health(self) -> Health:
        response = await self._request("GET", "/health")
        received = response.headers.get(CONTRACT_HEADER, "")
        if received.split(".")[0] != CONTRACT_VERSION.split(".")[0]:
            raise CoreError(
                "invalid_args",
                f"Santro Core speaks contract {received or '?'}, this client {CONTRACT_VERSION}. "
                "Update both from the same checkout.",
            )
        return Health.model_validate_json(response.content)

    async def sessions(self, limit: int = 20) -> Page[Session]:
        return await self._get("/sessions", Page[Session], limit=limit)

    async def create_session(
        self, title: str | None = None, channel: Literal["cli", "telegram"] = "cli"
    ) -> Session:
        response = await self._request(
            "POST", "/sessions", json={"title": title, "channel": channel}
        )
        return Session.model_validate_json(response.content)

    async def messages(self, session_id: str, limit: int = 50) -> Page[Message]:
        return await self._get(f"/sessions/{session_id}/messages", Page[Message], limit=limit)

    async def send(self, session_id: str, content: str) -> Accepted:
        response = await self._request(
            "POST", f"/sessions/{session_id}/messages", json={"content": content}
        )
        body = _ACCEPTED.validate_json(response.content)
        return Accepted(Message.model_validate(body["message"]), str(body["run_id"]))

    async def cancel(self, run_id: str) -> None:
        await self._request("POST", f"/runs/{run_id}/cancel")

    async def approvals(self, status: str | None = "pending") -> Page[Approval]:
        return await self._get("/approvals", Page[Approval], status=status, limit=100)

    async def decide(
        self,
        approval_id: str,
        approve: bool,
        channel: DecisionChannel,
        note: str | None = None,
    ) -> Approval:
        body = {"decision": "approve" if approve else "deny", "channel": channel, "note": note}
        return await self._post(f"/approvals/{approval_id}", Approval, body)

    async def notifications(self, unread: bool | None = None) -> Page[Notification]:
        return await self._get("/notifications", Page[Notification], unread=unread)

    async def settings(self) -> Settings:
        return await self._get("/settings", Settings)

    async def voice(self, command: VoiceCommand) -> VoiceStatus:
        return await self._post(f"/voice/{command}", VoiceStatus)

    async def brief(self, kind: Literal["morning", "evening"]) -> str:
        response = await self._request("POST", f"/briefs/{kind}/run")
        return str(_ACCEPTED.validate_json(response.content)["run_id"])

    async def kill(self) -> KillResult:
        return await self._post("/kill", KillResult)

    async def modes(self) -> list[VoiceModeInfo]:
        response = await self._request("GET", "/modes")
        return _MODES.validate_json(response.content)

    async def active_mode(self) -> VoiceModeInfo:
        return await self._get("/modes/active", VoiceModeInfo)

    async def switch_mode(
        self, mode: str, channel: Literal["cli", "telegram"] = "cli"
    ) -> VoiceModeInfo:
        response = await self._request(
            "PUT", "/modes/active", json={"mode": mode, "source": channel}
        )
        return VoiceModeInfo.model_validate_json(response.content)

    async def preview_mode(self, mode: str, text: str | None = None) -> str:
        body = {"text": text} if text else {}
        response = await self._request("POST", f"/modes/{mode}/preview", json=body)
        return str(_ACCEPTED.validate_json(response.content)["text"])

    # ------------------------------------------------------------------------- WebSocket

    @contextlib.asynccontextmanager
    async def events(self) -> AsyncIterator[EventFeed]:
        """Open the event stream. Open it *before* sending a message, so no event is missed."""
        ws_url = "ws" + self.url.removeprefix("http") + f"{API_PREFIX}/events?token={self._token}"
        try:
            connection = await websockets.connect(ws_url, open_timeout=10, proxy=None)
        except (OSError, websockets.WebSocketException) as exc:
            raise CoreError(
                "offline", f"Can't open Santro Core's event stream at {self.url}."
            ) from exc
        feed = EventFeed(connection)
        pump = asyncio.create_task(feed.pump())
        pinger = asyncio.create_task(feed.keepalive())
        try:
            yield feed
        finally:
            pinger.cancel()
            pump.cancel()
            await connection.close()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await asyncio.gather(pump, pinger, return_exceptions=True)


class EventFeed:
    """Events from one WebSocket connection, in order. Unknown or newer event shapes are
    skipped (a newer core of the same contract major may add events)."""

    def __init__(self, connection: Any) -> None:
        self._connection = connection
        self._queue: asyncio.Queue[AnyEvent | None] = asyncio.Queue()
        self.closed = False

    async def pump(self) -> None:
        try:
            async for raw in self._connection:
                try:
                    event = parse_event(raw)
                except (ValidationError, json.JSONDecodeError):
                    log.debug("skipped an event this client doesn't know")
                    continue
                await self._queue.put(event)
        except websockets.ConnectionClosed:
            pass
        finally:
            self.closed = True
            await self._queue.put(None)

    async def keepalive(self) -> None:
        while True:
            await asyncio.sleep(PING_EVERY_S)
            with contextlib.suppress(websockets.ConnectionClosed):
                await self._connection.send(json.dumps({"type": "ping"}))

    async def next(self, wait_s: float | None = None) -> AnyEvent:
        """The next event; raises ``CoreError("offline")`` when the stream closes."""
        event = await asyncio.wait_for(self._queue.get(), wait_s)
        if event is None:
            await self._queue.put(None)  # stay closed for later readers
            raise CoreError("offline", "Lost the connection to Santro Core.")
        return event

    def __aiter__(self) -> EventFeed:
        return self

    async def __anext__(self) -> AnyEvent:
        try:
            return await self.next()
        except CoreError:
            raise StopAsyncIteration from None

    async def until(self, predicate: Callable[[AnyEvent], bool], wait_s: float) -> AnyEvent:
        async with asyncio.timeout(wait_s):
            while True:
                event = await self.next()
                if predicate(event):
                    return event


def run_id_of(event: AnyEvent) -> str | None:
    """The run an event belongs to (directly, or through its action/approval/message)."""
    data = event.data
    direct = getattr(data, "run_id", None)
    if isinstance(direct, str):
        return direct
    for attr in ("action", "approval"):
        nested = getattr(data, attr, None)
        run_id = getattr(nested, "run_id", None)
        if isinstance(run_id, str):
            return run_id
    return None
