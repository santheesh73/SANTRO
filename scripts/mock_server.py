#!/usr/bin/env python
"""Santro mock server — contract §11.

A standalone, in-memory implementation of every REST endpoint (§4) and the WebSocket event
stream (§5), so the app and other clients can be built before the real core exists.

    uv run python scripts/mock_server.py              # http://127.0.0.1:7777/api/v1
    uv run python scripts/mock_server.py --speed 0.2  # scripted runs play 5x faster

Auth token: ``dev-token`` (also written to ``SANTRO_HOME/auth_token`` if that file is missing;
an existing token in that file is accepted too).

Scripted runs, chosen by the posted message's content (case-insensitive):

* ``approve``  → steps → ``tool.started`` → ``approval.requested`` (waits for
  ``POST /approvals/{id}``) → ``tool.finished`` → tokens → done. Add ``shell`` or ``dangerous``
  to get an app-only ``dangerous`` approval instead of a ``write`` one, ``email`` for a
  ``google.send_email`` approval, and ``untrusted`` to mark it as triggered by outside content.
* ``fail``     → ``run.finished`` with status ``failed``.
* ``slow``     → 10 s of steps (to test cancel).
* otherwise    → recall step, 1–2 tool calls, ~40 streamed tokens, done.

Mock-only debug endpoints (not in the OpenAPI): ``POST /mock/notify``, ``POST /mock/voice-cycle``,
``POST /mock/error``.

This file depends only on ``santro.api.schemas`` (the contract-mirrored models).
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import contextlib
import hashlib
import os
import shutil
import tempfile
import time
from collections.abc import Awaitable, Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Annotated, Any, Literal

import uvicorn
from fastapi import APIRouter, Depends, FastAPI, Query, Request, Response, WebSocket
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import JsonValue, ValidationError
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.types import ASGIApp, Receive, Scope, Send
from starlette.types import Message as AsgiMessage
from starlette.websockets import WebSocketDisconnect, WebSocketState

from santro import __version__ as core_version
from santro.api.schemas import (
    API_PREFIX,
    CONTRACT_HEADER,
    CONTRACT_VERSION,
    ERROR_HTTP_STATUS,
    SECURITY_HEADERS,
    Action,
    ApiError,
    Approval,
    ApprovalDecision,
    AudioDevice,
    Channel,
    ClientPing,
    ContractModel,
    ErrorCode,
    ErrorResponse,
    Fact,
    FactCreate,
    FactUpdate,
    Health,
    KillResult,
    Message,
    MessageAccepted,
    MessageCreate,
    MessageMeta,
    ModelSettings,
    ModePatch,
    ModePreview,
    ModePreviewAccepted,
    ModeSwitch,
    Notification,
    Page,
    Route,
    RunAccepted,
    Session,
    SessionCreate,
    SessionUpdate,
    Settings,
    SettingsPatch,
    Tier,
    Tool,
    ToolUpdate,
    VoiceDevices,
    VoiceModeInfo,
    VoiceOption,
    VoiceStatus,
    host_allowed,
    new_id,
    utcnow,
)
from santro.api.schemas import events as ev
from santro.api.schemas.models import (
    ActionStatus,
    ApprovalStatus,
    ApprovalTier,
    FactKind,
    NotificationKind,
    Priority,
)
from santro.modes.models import Engine
from santro.modes.registry import ModeRegistry
from voice import voices as voice_catalog

DEV_TOKEN = "dev-token"  # noqa: S105 - documented development credential
MOCK_VERSION = f"{core_version}-mock"
CORS_ORIGINS = ["tauri://localhost", "http://tauri.localhost", "http://localhost:1420"]
DEFAULT_PORT = 7777
MOCK_DEVICES = VoiceDevices(
    input=[
        AudioDevice(id="Built-in Microphone, Core Audio", name="Built-in Microphone", default=True),
        AudioDevice(id="USB Headset, Core Audio", name="USB Headset", default=False),
    ],
    output=[
        AudioDevice(id="Built-in Speakers, Core Audio", name="Built-in Speakers", default=True),
        AudioDevice(id="USB Headset, Core Audio", name="USB Headset", default=False),
    ],
)
CLIENT_QUEUE_SIZE = 1000
ERROR_RESPONSES: dict[int | str, dict[str, Any]] = {
    "4XX": {"model": ErrorResponse, "description": "Client error (contract §3 ApiError)"},
    "5XX": {"model": ErrorResponse, "description": "Server error (contract §3 ApiError)"},
}


# ============================================================================ config & errors


@dataclass(slots=True)
class MockConfig:
    home: Path | None = None
    """Where to write ``auth_token`` if missing; ``None`` → ``SANTRO_HOME`` / ``~/.santro``."""
    speed: float = 1.0
    """Multiplier for every scripted delay (``0.01`` makes runs near-instant in tests)."""
    approval_ttl_s: float = 300.0
    ws_idle_timeout_s: float = 60.0
    write_token_file: bool = True


class MockApiError(Exception):
    def __init__(self, code: ErrorCode, message: str, details: JsonValue | None = None) -> None:
        super().__init__(message)
        self.error = ApiError(code=code, message=message, details=details)


def error_response(error: ApiError) -> JSONResponse:
    body = ErrorResponse(error=error).model_dump(mode="json")
    return JSONResponse(body, status_code=ERROR_HTTP_STATUS[error.code])


class ContractMiddleware:
    """Outermost ASGI layer, as in the core: loopback ``Host`` only (contract §1),
    ``X-Santro-Contract`` + security headers on every response, JSON 500s for crashes."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return
        host = next((bytes(v).decode("latin-1") for k, v in scope["headers"] if k == b"host"), None)
        if not host_allowed(host):
            if scope["type"] == "websocket":
                await send({"type": "websocket.close", "code": 1008})
                return
            refused = error_response(ApiError(code="permission", message="Host not allowed"))
            refused.headers.update({CONTRACT_HEADER: CONTRACT_VERSION, **dict(SECURITY_HEADERS)})
            await refused(scope, receive, send)
            return
        if scope["type"] == "websocket":
            await self.app(scope, receive, send)
            return
        started = False

        async def send_with_header(message: AsgiMessage) -> None:
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
                headers = list(message.get("headers", []))
                headers.append((CONTRACT_HEADER.lower().encode(), CONTRACT_VERSION.encode()))
                present = {name.lower() for name, _ in headers}
                headers.extend(
                    (name.encode(), value.encode())
                    for name, value in SECURITY_HEADERS
                    if name.encode() not in present
                )
                message["headers"] = headers
            await send(message)

        try:
            await self.app(scope, receive, send_with_header)
        except Exception:
            if started:
                raise
            response = error_response(ApiError(code="internal", message="Internal server error"))
            await response(scope, receive, send_with_header)


# ============================================================================ helpers


def encode_cursor(offset: int) -> str:
    return base64.urlsafe_b64encode(f"o:{offset}".encode()).decode().rstrip("=")


def decode_cursor(cursor: str | None) -> int:
    if not cursor:
        return 0
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        raw = base64.urlsafe_b64decode(padded.encode()).decode()
        if not raw.startswith("o:"):
            raise ValueError(raw)
        offset = int(raw[2:])
        if offset < 0:
            raise ValueError(raw)
    except (ValueError, UnicodeDecodeError) as exc:
        raise MockApiError("validation_error", "Invalid pagination cursor") from exc
    return offset


def paginate[T](items: Sequence[T], limit: int, cursor: str | None) -> Page[T]:
    offset = decode_cursor(cursor)
    window = list(items[offset : offset + limit])
    next_offset = offset + limit
    return Page[T](
        items=window, next_cursor=encode_cursor(next_offset) if next_offset < len(items) else None
    )


LimitQuery = Annotated[int, Query(ge=1, le=200)]


def ago(**kwargs: float) -> datetime:
    return utcnow() - timedelta(**kwargs)


def ms_since(start: float) -> int:
    return round((time.monotonic() - start) * 1000)


def summarize(text: str) -> str:
    return text if len(text) <= 280 else text[:277] + "..."


# ============================================================================ event hub


@dataclass(eq=False)
class Client:
    queue: asyncio.Queue[str] = field(default_factory=lambda: asyncio.Queue(CLIENT_QUEUE_SIZE))
    overflowed: bool = False


class Hub:
    """Fan-out of events to every connected WebSocket client."""

    def __init__(self) -> None:
        self.clients: set[Client] = set()
        self.history: list[ev.EventBase] = []
        """Last events, for debugging and tests."""

    def publish(self, event: ev.EventBase) -> None:
        self.history.append(event)
        del self.history[:-500]
        raw = event.model_dump_json()
        is_level = getattr(event, "type", "") == "voice.level"
        for client in list(self.clients):
            try:
                client.queue.put_nowait(raw)
            except asyncio.QueueFull:
                if not is_level:  # drop voice.level first; anything else means a stuck client
                    client.overflowed = True


# ============================================================================ seed data


def default_settings() -> Settings:
    return Settings(
        profile="balanced",
        models=ModelSettings(
            main="qwen3:8b",
            router="qwen3:1.7b",
            embed="bge-m3",
            stt="small",
            tts="kokoro",
            tts_voice="bm_george",
        ),
    )


def _schema(props: dict[str, JsonValue], required: list[str]) -> dict[str, JsonValue]:
    return {"type": "object", "properties": props, "required": list(required)}


_S: dict[str, JsonValue] = {"type": "string"}
_I: dict[str, JsonValue] = {"type": "integer"}

SEED_TOOLS: list[tuple[str, str, Tier, bool, dict[str, JsonValue]]] = [
    (
        "apps.launch",
        "Open an installed application by name.",
        "safe",
        False,
        _schema({"name": _S}, ["name"]),
    ),
    (
        "apps.close",
        "Close a running application by name.",
        "write",
        False,
        _schema({"name": _S}, ["name"]),
    ),
    (
        "apps.open_url",
        "Open a URL in the default browser.",
        "safe",
        False,
        _schema({"url": _S}, ["url"]),
    ),
    ("apps.lock_screen", "Lock the computer.", "safe", False, _schema({}, [])),
    ("media.play_pause", "Play or pause media.", "safe", False, _schema({}, [])),
    ("media.next", "Skip to the next track.", "safe", False, _schema({}, [])),
    (
        "media.volume_set",
        "Set the system output volume (0–100).",
        "safe",
        False,
        _schema({"level": {"type": "integer", "minimum": 0, "maximum": 100}}, ["level"]),
    ),
    (
        "media.mute",
        "Mute or unmute system audio.",
        "safe",
        False,
        _schema({"on": {"type": "boolean"}}, []),
    ),
    ("notes.todo_list", "List open todos.", "read", False, _schema({}, [])),
    (
        "notes.list",
        "List notes, optionally filtered by a search query.",
        "read",
        False,
        _schema({"query": _S, "limit": _I}, []),
    ),
    (
        "notes.create",
        "Create a new markdown note.",
        "safe",
        False,
        _schema({"title": _S, "body": _S}, ["title", "body"]),
    ),
    (
        "notes.todo_add",
        "Add an item to the todo list.",
        "safe",
        False,
        _schema({"text": _S}, ["text"]),
    ),
    (
        "web.search",
        "Search the web and return the top results.",
        "read",
        True,
        _schema({"query": _S}, ["query"]),
    ),
    (
        "web.fetch",
        "Fetch a web page and return its readable text.",
        "read",
        True,
        _schema({"url": _S}, ["url"]),
    ),
    (
        "fs.search",
        "Find files by name or content inside the allowed folders.",
        "read",
        False,
        _schema({"query": _S}, ["query"]),
    ),
    (
        "fs.read",
        "Read a text file inside the allowed folders.",
        "read",
        True,
        _schema({"path": _S}, ["path"]),
    ),
    (
        "fs.write",
        "Write a text file inside the allowed folders.",
        "write",
        False,
        _schema({"path": _S, "content": _S}, ["path", "content"]),
    ),
    (
        "fs.delete",
        "Move a file to Santro's trash.",
        "dangerous",
        False,
        _schema({"path": _S}, ["path"]),
    ),
    (
        "shell.run",
        "Run an allow-listed command (argv list, no shell).",
        "dangerous",
        False,
        _schema({"argv": {"type": "array", "items": _S}, "cwd": _S}, ["argv"]),
    ),
    (
        "browser.read_page",
        "Read the visible text of the current browser page.",
        "read",
        True,
        _schema({}, []),
    ),
    (
        "browser.submit",
        "Press a button or submit a form on the current page.",
        "write",
        False,
        _schema({"target": _S}, []),
    ),
    (
        "github.ci_status",
        "Get the latest CI run status for a repository.",
        "read",
        False,
        _schema({"repo": _S}, ["repo"]),
    ),
    (
        "github.create_issue",
        "Create an issue in a GitHub repository.",
        "write",
        False,
        _schema({"repo": _S, "title": _S, "body": _S}, ["repo", "title"]),
    ),
    (
        "google.gmail_search",
        "Search Gmail messages.",
        "read",
        True,
        _schema({"query": _S}, ["query"]),
    ),
    (
        "google.gmail_send",
        "Send an email from the user's Gmail.",
        "write",
        False,
        _schema({"to": _S, "subject": _S, "body": _S}, ["to", "subject", "body"]),
    ),
    (
        "google.calendar_list_events",
        "List upcoming calendar events.",
        "read",
        False,
        _schema({"days": _I}, []),
    ),
    (
        "google.calendar_create_event",
        "Create a calendar event.",
        "write",
        False,
        _schema({"title": _S, "start": _S, "end": _S}, ["title", "start", "end"]),
    ),
]


# ============================================================================ the mock core


@dataclass(slots=True)
class MockRun:
    id: str
    session_id: str
    message_id: str
    channel: Channel
    route: Route
    task: asyncio.Task[None] | None = None
    started: float = field(default_factory=time.monotonic)
    finished: bool = False


class ScriptedFailureError(Exception):
    pass


class MockModeRegistry(ModeRegistry):
    """The real presets and override files, in a throwaway folder, with every voice "downloaded"."""

    def installed(self, voice: str, engine: Engine, settings: Settings) -> bool:
        del voice, engine, settings
        return True


class MockCore:
    def __init__(self, config: MockConfig) -> None:
        self.config = config
        self.hub = Hub()
        self.started = time.monotonic()
        self.tokens: set[str] = {DEV_TOKEN}
        self.sessions: dict[str, Session] = {}
        self.messages: dict[str, list[Message]] = {}
        self.actions: dict[str, Action] = {}
        self.approvals: dict[str, Approval] = {}
        self.approval_waiters: dict[str, asyncio.Future[Approval]] = {}
        self.facts: dict[str, Fact] = {}
        self.notifications: dict[str, Notification] = {}
        self.settings = default_settings()
        self.tools: dict[str, Tool] = {
            name: Tool(
                name=name,
                server=name.split(".", 1)[0],
                description=desc,
                tier=tier,
                untrusted_output=untrusted,
                enabled=True,
                input_schema=schema,
            )
            for name, desc, tier, untrusted, schema in SEED_TOOLS
        }
        self.runs: dict[str, MockRun] = {}
        self.voice = VoiceStatus(running=True, state="idle", available=True, reason=None)
        self.voice_task: asyncio.Task[None] | None = None
        self.background: set[asyncio.Task[Any]] = set()
        self._reply: dict[str, list[str]] = {}
        """Tokens streamed so far per run, so an interrupted reply still gets assistant.done."""
        self._utterance: tuple[str, str] = ("", "")
        self._modes_dir = Path(tempfile.mkdtemp(prefix="santro-mock-modes-"))
        self.modes = MockModeRegistry(self._modes_dir, self._modes_dir / "voice-models")
        self._seed()

    # ------------------------------------------------------------------ lifecycle

    def setup_token_file(self) -> None:
        if not self.config.write_token_file:
            return
        raw_home = self.config.home or Path(os.environ.get("SANTRO_HOME") or "~/.santro")
        path = raw_home.expanduser() / "auth_token"
        try:
            existing = path.read_text(encoding="utf-8").strip()
        except FileNotFoundError:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(DEV_TOKEN + "\n", encoding="utf-8")
            with contextlib.suppress(OSError):
                path.chmod(0o600)
            return
        if existing:
            self.tokens.add(existing)

    async def shutdown(self) -> None:
        tasks = [t for t in self.background if not t.done()]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        shutil.rmtree(self._modes_dir, ignore_errors=True)

    def spawn(self, coro: Awaitable[Any]) -> asyncio.Task[Any]:
        task: asyncio.Task[Any] = asyncio.ensure_future(coro)
        self.background.add(task)
        task.add_done_callback(self.background.discard)
        return task

    async def sleep(self, seconds: float) -> None:
        await asyncio.sleep(seconds * self.config.speed)

    def publish(self, event: ev.EventBase) -> None:
        self.hub.publish(event)

    # ------------------------------------------------------------------ seed

    def _seed(self) -> None:
        specs: list[tuple[str, Channel, float, list[tuple[str, str]]]] = [
            (
                "Planning the week",
                "app",
                50,
                [
                    ("user", "What's on my calendar this week?"),
                    (
                        "assistant",
                        "Three meetings: standup Monday 10:00, design review Wednesday "
                        "15:00 and a 1:1 Friday 11:00.",
                    ),
                    ("user", "Block Thursday afternoon for deep work."),
                    ("assistant", "Done — Thursday 14:00–18:00 is blocked as “Deep work”."),
                ],
            ),
            (
                "Quick questions",
                "voice",
                26,
                [
                    ("user", "What's the time?"),
                    ("assistant", "It's 9:42 in the morning."),
                    ("user", "Open VS Code."),
                    ("assistant", "Opening VS Code."),
                ],
            ),
            (
                "CI follow-up",
                "telegram",
                3,
                [
                    ("user", "Why did the last CI run fail?"),
                    (
                        "assistant",
                        "The test job failed: test_router_timeout expected 1.5 s but the "
                        "router took 2.1 s.",
                    ),
                ],
            ),
        ]
        for title, channel, hours, turns in specs:
            created = ago(hours=hours)
            sid = new_id("ses")
            msgs: list[Message] = []
            for i, (role, content) in enumerate(turns):
                meta = MessageMeta(channel=channel)
                if role == "assistant":
                    meta = MessageMeta(channel=channel, route="agent", model="qwen3:8b")
                msgs.append(
                    Message(
                        id=new_id("msg"),
                        session_id=sid,
                        role=role,  # type: ignore[arg-type]
                        content=content,
                        run_id=None,
                        created_at=created + timedelta(minutes=i),
                        meta=meta,
                    )
                )
            self.messages[sid] = msgs
            self.sessions[sid] = Session(
                id=sid,
                title=title,
                channel=channel,
                created_at=created,
                updated_at=msgs[-1].created_at,
                message_count=len(msgs),
            )

        fact_specs: list[tuple[FactKind, str | None, str, float]] = [
            ("profile", "preferred_editor", "VS Code", 400),
            ("profile", "name", "Santheesh", 500),
            ("profile", "music_app", "Spotify", 300),
            ("semantic", None, "Santheesh is building Santro, a local-first AI assistant.", 120),
            ("semantic", None, "Prefers concise answers and dark mode everywhere.", 60),
        ]
        for kind, key, content, hours in fact_specs:
            fid = new_id("fct")
            self.facts[fid] = Fact(
                id=fid,
                kind=kind,
                key=key,
                content=content,
                source="user" if kind == "profile" else "memory_writer",
                source_ref=None,
                created_at=ago(hours=hours),
                updated_at=ago(hours=hours),
            )

        notif_specs: list[tuple[NotificationKind, str, str, Priority, bool, float]] = [
            (
                "brief",
                "Morning brief",
                "Clear skies, 3 meetings, 2 unread VIP emails.",
                "normal",
                True,
                20,
            ),
            (
                "ci",
                "CI failed: santheesh73/SANTRO",
                "Workflow “ci” failed on main (tests).",
                "high",
                False,
                2,
            ),
            (
                "email",
                "Email from Priya",
                "Re: design review — can we move it to 4 pm?",
                "normal",
                False,
                1,
            ),
            ("calendar", "Standup in 10 minutes", "Daily standup · Google Meet", "low", False, 0.2),
        ]
        for nkind, title, body, priority, read, hours in notif_specs:
            nid = new_id("ntf")
            self.notifications[nid] = Notification(
                id=nid,
                kind=nkind,
                title=title,
                body=body,
                priority=priority,
                link="https://github.com/santheesh73/SANTRO/actions" if nkind == "ci" else None,
                created_at=ago(hours=hours),
                read=read,
                delivered_via=["app", "voice"] if priority == "high" else ["app"],
            )

        sids = list(self.sessions)
        action_specs: list[tuple[str, dict[str, JsonValue], Tier, ActionStatus, str | None]] = [
            ("google.calendar_list_events", {"days": 7}, "read", "succeeded", "3 events found"),
            (
                "google.calendar_create_event",
                {"title": "Deep work", "start": "Thu 14:00", "end": "Thu 18:00"},
                "write",
                "succeeded",
                "Created “Deep work” on Thursday",
            ),
            ("apps.launch", {"name": "vscode"}, "safe", "succeeded", "Opened VS Code"),
            ("media.volume_set", {"level": 40}, "safe", "succeeded", "Volume set to 40"),
            (
                "github.ci_status",
                {"repo": "santheesh73/SANTRO"},
                "read",
                "succeeded",
                "Last run failed (tests)",
            ),
            ("web.search", {"query": "router timeout pytest"}, "read", "failed", None),
            ("shell.run", {"argv": ["git", "push", "--force"]}, "dangerous", "denied", None),
            (
                "fs.write",
                {"path": "~/Documents/notes.md", "content": "…"},
                "write",
                "cancelled",
                None,
            ),
        ]
        for i, (tool, args, tier, status, summary) in enumerate(action_specs):
            aid = new_id("act")
            started = ago(hours=40 - i * 5)
            error = None
            if status == "failed":
                error = ApiError(code="timeout", message="web.search timed out after 30 s")
            self.actions[aid] = Action(
                id=aid,
                run_id=None,
                session_id=sids[min(i // 3, len(sids) - 1)],
                tool=tool,
                args=args,
                tier=tier,
                untrusted_origin=False,
                status=status,
                started_at=started,
                finished_at=started + timedelta(milliseconds=420),
                duration_ms=420,
                result_summary=summary,
                error=error,
            )

    # ------------------------------------------------------------------ lookups

    def get_session(self, session_id: str) -> Session:
        session = self.sessions.get(session_id)
        if session is None:
            raise MockApiError("not_found", f"Session {session_id} not found")
        return session

    def pending_approvals(self) -> int:
        return sum(1 for a in self.approvals.values() if a.status == "pending")

    def find_or_create_session(self, title: str, channel: Channel) -> Session:
        for session in self.sessions.values():
            if session.title == title and session.channel == channel:
                return session
        return self.create_session(title, channel)

    def create_session(self, title: str, channel: Channel) -> Session:
        now = utcnow()
        session = Session(
            id=new_id("ses"),
            title=title,
            channel=channel,
            created_at=now,
            updated_at=now,
            message_count=0,
        )
        self.sessions[session.id] = session
        self.messages[session.id] = []
        return session

    def add_message(self, message: Message) -> None:
        self.messages.setdefault(message.session_id, []).append(message)
        session = self.sessions.get(message.session_id)
        if session is not None:
            self.sessions[session.id] = session.model_copy(
                update={
                    "updated_at": message.created_at,
                    "message_count": session.message_count + 1,
                }
            )

    def update_session(self, session_id: str, **changes: Any) -> Session:
        session = self.get_session(session_id).model_copy(
            update={**changes, "updated_at": utcnow()}
        )
        self.sessions[session_id] = session
        self.publish(
            ev.SessionUpdatedEvent(
                session_id=session_id, data=ev.SessionUpdatedData(session=session)
            )
        )
        return session

    # ------------------------------------------------------------------ runs

    def start_run(
        self,
        session: Session,
        content: str,
        *,
        role: Literal["user", "system"] = "user",
        channel: Channel | None = None,
        route: Route | None = None,
        script: Callable[[MockRun, str], Awaitable[None]] | None = None,
    ) -> tuple[Message, MockRun]:
        channel = channel or session.channel
        route = route or self.classify(content)
        message = Message(
            id=new_id("msg"),
            session_id=session.id,
            role=role,
            content=content,
            run_id=None,
            created_at=utcnow(),
            meta=MessageMeta(channel=channel),
        )
        run = MockRun(
            id=new_id("run"),
            session_id=session.id,
            message_id=message.id,
            channel=channel,
            route=route,
        )
        message = message.model_copy(update={"run_id": run.id})
        self.add_message(message)
        self.runs[run.id] = run
        run.task = self.spawn(self.play_run(run, content, script or self.pick_script(content)))
        return message, run

    @staticmethod
    def classify(content: str) -> Route:
        lowered = content.lower().strip()
        fast = (
            "open ",
            "launch ",
            "close ",
            "volume",
            "pause",
            "play ",
            "mute",
            "what's the time",
            "what time",
            "add ",
        )
        return "fast" if lowered.startswith(fast) or lowered in {"pause", "mute"} else "agent"

    def pick_script(self, content: str) -> Callable[[MockRun, str], Awaitable[None]]:
        lowered = content.lower()
        if "approve" in lowered:
            return self.script_approval
        if "fail" in lowered:
            return self.script_fail
        if "slow" in lowered:
            return self.script_slow
        return self.script_default

    async def play_run(
        self, run: MockRun, content: str, script: Callable[[MockRun, str], Awaitable[None]]
    ) -> None:
        self.publish(
            ev.RunStartedEvent(
                session_id=run.session_id,
                data=ev.RunStartedData(
                    run_id=run.id, message_id=run.message_id, route=run.route, channel=run.channel
                ),
            )
        )
        status: ev.RunStatus = "succeeded"
        error: ApiError | None = None
        self._reply[run.id] = []
        try:
            await script(run, content)
        except asyncio.CancelledError:
            status = "cancelled"
            error = ApiError(code="cancelled", message="Run cancelled")
            self._abort_run_side_effects(run)
        except ScriptedFailureError as exc:
            status = "failed"
            error = ApiError(code="internal", message=str(exc))
        except Exception:
            status = "failed"
            error = ApiError(code="internal", message="Mock run crashed")
        finally:
            partial = self._reply.pop(run.id, None)
            if partial and status != "succeeded":
                # Contract §5: assistant.done is omitted only if nothing was replied yet.
                self._finish_reply(run, "".join(partial), extra={"interrupted": True})
            run.finished = True
            self.publish(
                ev.RunFinishedEvent(
                    session_id=run.session_id,
                    data=ev.RunFinishedData(
                        run_id=run.id,
                        status=status,
                        duration_ms=ms_since(run.started),
                        error=error,
                    ),
                )
            )
            self._auto_title(run)

    def _abort_run_side_effects(self, run: MockRun) -> None:
        now = utcnow()
        for action in list(self.actions.values()):
            if action.run_id == run.id and action.status == "running":
                cancelled = action.model_copy(
                    update={
                        "status": "cancelled",
                        "finished_at": now,
                        "duration_ms": int((now - action.started_at).total_seconds() * 1000),
                        "error": ApiError(code="cancelled", message="Run cancelled"),
                    }
                )
                self.actions[action.id] = cancelled
                self.publish(
                    ev.ToolFinishedEvent(
                        session_id=run.session_id,
                        data=ev.ToolEventData(run_id=run.id, action=cancelled),
                    )
                )
        for approval in list(self.approvals.values()):
            if approval.run_id == run.id and approval.status == "pending":
                self._resolve_approval(approval.id, "expired", None)

    async def step(self, run: MockRun, kind: ev.StepKind, text: str, delay: float = 0.25) -> None:
        self.publish(
            ev.AgentStepEvent(
                session_id=run.session_id,
                data=ev.AgentStepData(run_id=run.id, step_id=new_id("stp"), kind=kind, text=text),
            )
        )
        await self.sleep(delay)

    def _start_action(
        self,
        run: MockRun,
        tool: str,
        args: dict[str, JsonValue],
        tier: Tier,
        *,
        untrusted_origin: bool = False,
    ) -> Action:
        action = Action(
            id=new_id("act"),
            run_id=run.id,
            session_id=run.session_id,
            tool=tool,
            args=args,
            tier=tier,
            untrusted_origin=untrusted_origin,
            status="running",
            started_at=utcnow(),
            finished_at=None,
            duration_ms=None,
            result_summary=None,
            error=None,
        )
        self.actions[action.id] = action
        self.publish(
            ev.ToolStartedEvent(
                session_id=run.session_id, data=ev.ToolEventData(run_id=run.id, action=action)
            )
        )
        return action

    def _finish_action(
        self,
        run: MockRun,
        action: Action,
        status: ActionStatus,
        summary: str | None,
        error: ApiError | None = None,
    ) -> Action:
        now = utcnow()
        done = action.model_copy(
            update={
                "status": status,
                "finished_at": now,
                "duration_ms": int((now - action.started_at).total_seconds() * 1000),
                "result_summary": summarize(summary) if summary else None,
                "error": error,
            }
        )
        self.actions[action.id] = done
        self.publish(
            ev.ToolFinishedEvent(
                session_id=run.session_id, data=ev.ToolEventData(run_id=run.id, action=done)
            )
        )
        return done

    async def call_tool(
        self, run: MockRun, tool: str, args: dict[str, JsonValue], summary: str
    ) -> Action:
        tier = self.tools[tool].tier if tool in self.tools else "read"
        action = self._start_action(run, tool, args, tier)
        await self.sleep(0.3)
        return self._finish_action(run, action, "succeeded", summary)

    async def stream_reply(self, run: MockRun, text: str) -> Message:
        message_id = new_id("msg")
        buffer = self._reply.setdefault(run.id, [])
        words = text.split(" ")
        for i, word in enumerate(words):
            delta = word if i == len(words) - 1 else word + " "
            buffer.append(delta)
            self.publish(
                ev.AssistantTokenEvent(
                    session_id=run.session_id,
                    data=ev.AssistantTokenData(run_id=run.id, message_id=message_id, delta=delta),
                )
            )
            await self.sleep(0.03)
        self._reply.pop(run.id, None)
        return self._finish_reply(run, text, message_id=message_id)

    def _finish_reply(
        self,
        run: MockRun,
        text: str,
        *,
        message_id: str | None = None,
        extra: dict[str, JsonValue] | None = None,
    ) -> Message:
        message = Message(
            id=message_id or new_id("msg"),
            session_id=run.session_id,
            role="assistant",
            content=text,
            run_id=run.id,
            created_at=utcnow(),
            meta=MessageMeta(
                route=run.route,
                model=self.settings.models.main,
                channel=run.channel,
                mode=self.active_mode_id(),
                **(extra or {}),
            ),
        )
        if run.session_id in self.sessions:
            self.add_message(message)
        self.publish(
            ev.AssistantDoneEvent(
                session_id=run.session_id,
                data=ev.AssistantDoneData(run_id=run.id, message=message),
            )
        )
        return message

    def _auto_title(self, run: MockRun) -> None:
        """Title a "New chat" session from its first user message (emits session.updated)."""
        session = self.sessions.get(run.session_id)
        if session is not None and session.title == "New chat":
            first = next((m for m in self.messages[session.id] if m.role == "user"), None)
            if first is not None:
                words = first.content.split()
                title = " ".join(words[:6]) + ("…" if len(words) > 6 else "")
                self.update_session(session.id, title=title[:80])

    # -- scripts ---------------------------------------------------------

    async def script_default(self, run: MockRun, content: str) -> None:
        digest = int(hashlib.sha256(content.encode()).hexdigest(), 16)
        await self.step(run, "recall", "Recalled 2 relevant memories and your profile.")
        await self.step(run, "plan", "Checking your notes, then the web.")
        await self.call_tool(
            run, "notes.list", {"query": content[:40], "limit": 5}, "Found 2 matching notes"
        )
        if digest % 2 == 0:
            await self.call_tool(
                run, "web.search", {"query": content[:80]}, "5 results from the web"
            )
        snippet = content.strip().rstrip("?.!")[:60]
        reply = (
            f"Here's what I found about “{snippet}”. Your notes mention it twice, most recently "
            "last Tuesday, and the web results agree with them. The short version: it's on "
            "track, nothing needs your attention right now, and I can dig deeper or save a "
            "summary to your notes whenever you like."
        )
        await self.stream_reply(run, reply)

    async def script_fail(self, run: MockRun, content: str) -> None:
        await self.step(run, "recall", "Recalled your profile.")
        await self.step(run, "plan", "Trying the requested operation.")
        raise ScriptedFailureError("Scripted failure (mock): the message contained “fail”.")

    async def script_slow(self, run: MockRun, content: str) -> None:
        await self.step(run, "recall", "Recalled your profile.", delay=0)
        for i in range(1, 11):
            kind: ev.StepKind = "plan" if i % 2 else "reflect"
            await self.step(run, kind, f"Working on it… step {i}/10", delay=1.0)
        await self.stream_reply(run, "That took a while, but it's done.")

    async def script_approval(self, run: MockRun, content: str) -> None:
        lowered = content.lower()
        dangerous = "shell" in lowered or "dangerous" in lowered
        untrusted = "untrusted" in lowered
        tier: ApprovalTier
        if dangerous:
            tool, tier = "shell.run", "dangerous"
            args: dict[str, JsonValue] = {"argv": ["git", "status"], "cwd": "~/Documents/santro"}
            reason = "You asked me to run a command in your project folder."
            preview = "git status"
        elif "email" in lowered:
            tool, tier = "google.send_email", "write"
            args = {
                "to": ["landlord@example.com"],
                "subject": "Rent for December",
                "body": "Hi, I'll pay the rent on Friday. Thanks!",
            }
            reason = "You asked me to reply to your landlord."
            preview = "Hi, I'll pay the rent on Friday. Thanks!"
        else:
            tool, tier = "github.create_issue", "write"
            args = {
                "repo": "santheesh73/SANTRO",
                "title": "Follow up on router timeout",
                "body": "The router took 2.1 s in CI; budget is 1.5 s.",
            }
            reason = "You asked me to file a GitHub issue."
            preview = "santheesh73/SANTRO — “Follow up on router timeout”"
        await self.step(run, "recall", "Recalled your profile.")
        await self.step(run, "plan", f"I'll use {tool}; it needs your approval.")
        action = self._start_action(run, tool, args, tier, untrusted_origin=untrusted)
        now = utcnow()
        approval = Approval(
            id=new_id("apr"),
            run_id=run.id,
            session_id=run.session_id,
            action_id=action.id,
            tool=tool,
            args=args,
            tier=tier,
            untrusted_origin=untrusted,
            reason=(
                f"{reason} It follows content from an email I read — check that you asked for this."
                if untrusted
                else reason
            ),
            preview=preview,
            voice_allowed=not (dangerous or untrusted),
            status="pending",
            created_at=now,
            expires_at=now + timedelta(seconds=self.config.approval_ttl_s),
            resolved_by=None,
        )
        self.approvals[approval.id] = approval
        waiter: asyncio.Future[Approval] = asyncio.get_running_loop().create_future()
        self.approval_waiters[approval.id] = waiter
        self.publish(
            ev.ApprovalRequestedEvent(
                session_id=run.session_id, data=ev.ApprovalEventData(approval=approval)
            )
        )
        try:
            resolved = await asyncio.wait_for(
                asyncio.shield(waiter), timeout=self.config.approval_ttl_s
            )
        except TimeoutError:
            resolved = self._resolve_approval(approval.id, "expired", None)
        finally:
            self.approval_waiters.pop(approval.id, None)

        if resolved.status == "approved":
            await self.step(run, "tool", f"Running {tool}…", delay=0.3)
            summary, reply = {
                "github.create_issue": (
                    "Created issue #42",
                    "Done — I filed issue #42 in santheesh73/SANTRO.",
                ),
                "google.send_email": ("Sent to landlord@example.com", "Sent."),
            }.get(tool, ("Exit code 0", "Done. git status reports a clean working tree."))
            self._finish_action(run, action, "succeeded", summary)
        elif resolved.status == "denied":
            self._finish_action(run, action, "denied", "Denied by you")
            reply = "Okay, I won't do that."
        else:
            self._finish_action(run, action, "cancelled", "Approval expired")
            reply = "The approval expired, so I didn't go ahead."
        await self.stream_reply(run, reply)

    # ------------------------------------------------------------------ approvals

    def _resolve_approval(
        self, approval_id: str, status: ApprovalStatus, by: Channel | None
    ) -> Approval:
        approval = self.approvals[approval_id].model_copy(
            update={"status": status, "resolved_by": by}
        )
        self.approvals[approval_id] = approval
        self.publish(
            ev.ApprovalResolvedEvent(
                session_id=approval.session_id, data=ev.ApprovalEventData(approval=approval)
            )
        )
        waiter = self.approval_waiters.get(approval_id)
        if waiter is not None and not waiter.done():
            waiter.set_result(approval)
        return approval

    def decide(self, approval_id: str, decision: ApprovalDecision) -> Approval:
        approval = self.approvals.get(approval_id)
        if approval is None:
            raise MockApiError("not_found", f"Approval {approval_id} not found")
        if approval.status != "pending":
            raise MockApiError("conflict", f"Approval is already {approval.status}")
        approve = decision.decision == "approve"
        app_only = approval.tier == "dangerous" or approval.untrusted_origin
        channel = decision.channel or "app"
        if approve and app_only and channel != "app":
            what = (
                "Actions based on external content"
                if approval.untrusted_origin
                else (f"{approval.tier} actions")
            )
            raise MockApiError("permission", f"{what} can only be approved in the Santro app")
        status: ApprovalStatus = "approved" if approve else "denied"
        return self._resolve_approval(approval_id, status, channel)

    # ------------------------------------------------------------------ kill

    async def kill(self) -> KillResult:
        live = [r for r in self.runs.values() if not r.finished and r.task is not None]
        running_actions = sum(1 for a in self.actions.values() if a.status == "running")
        for run in live:
            assert run.task is not None
            run.task.cancel()
        for approval in list(self.approvals.values()):
            if approval.status == "pending":
                self._resolve_approval(approval.id, "expired", None)
        voice_stopped = self._stop_voice_activity()
        tasks = [r.task for r in live if r.task is not None]
        if tasks:
            await asyncio.wait(tasks, timeout=0.4)
        return KillResult(
            cancelled_runs=len(live),
            cancelled_actions=running_actions,
            voice_stopped=voice_stopped,
        )

    # ------------------------------------------------------------------ voice

    def set_voice(self, **changes: Any) -> VoiceStatus:
        previous = self.voice.state
        self.voice = self.voice.model_copy(update=changes)
        if self.voice.state != previous:
            self.publish(ev.VoiceStateEvent(data=ev.VoiceStateData(state=self.voice.state)))
        return self.voice

    # ------------------------------------------------------------------ voice modes

    def active_mode_id(self) -> str:
        wanted = self.settings.modes.active
        return wanted if self.modes.get(wanted) is not None else "normal"

    def mode_info(self, mode_id: str | None = None) -> VoiceModeInfo:
        return self.modes.info(mode_id or self.active_mode_id(), self.settings)

    def lookup_mode(self, mode_id: str) -> None:
        if self.modes.get(mode_id) is None:
            raise MockApiError("not_found", f"Mode {mode_id} not found")

    def publish_mode(self, previous: str, source: Channel | Literal["auto"]) -> VoiceModeInfo:
        info = self.mode_info()
        data = ev.ModeChangedData(previous=previous, mode=info, source=source)
        self.publish(ev.ModeChangedEvent(data=data))
        return info

    def apply_settings(self, patch: dict[str, Any]) -> None:
        merged = _deep_merge(self.settings.model_dump(), patch)
        self.settings = Settings.model_validate(merged)
        self.publish(ev.SettingsUpdatedEvent(data=ev.SettingsUpdatedData(settings=self.settings)))

    async def speak_sample(self) -> None:
        """A mode preview: the voice speaks for ~1.5 s, then goes back to idle."""
        if self.voice.state == "speaking":
            return
        self.set_voice(state="speaking")
        for tick in range(30):
            rms = 0.2 + 0.4 * abs(((tick * 3) % 16) - 8) / 8
            self.publish(
                ev.VoiceLevelEvent(data=ev.VoiceLevelData(rms=round(rms, 3), source="tts"))
            )
            await self.sleep(0.05)
        self.set_voice(state="idle")

    def _stop_voice_activity(self) -> bool:
        active = self.voice.state in ("listening", "thinking", "speaking")
        if self.voice_task is not None and not self.voice_task.done():
            self.voice_task.cancel()
            active = True
        self.voice_task = None
        if active:
            self.set_voice(state="idle")
        return active

    def ptt_start(self) -> VoiceStatus:
        if not self.voice.running:
            raise MockApiError("conflict", "Voice is not running; POST /voice/start first")
        if self.voice.state == "muted":
            raise MockApiError("conflict", "Voice is muted; POST /voice/unmute first")
        if self.voice.state == "listening":
            return self.voice
        self._stop_voice_activity()
        status = self.set_voice(state="listening")
        self.voice_task = self.spawn(self._listen())
        return status

    def ptt_stop(self) -> VoiceStatus:
        if self.voice.state != "listening" or self.voice_task is None:
            return self.voice
        self.voice_task.cancel()
        self.voice_task = self.spawn(self._respond(self._utterance))
        return self.set_voice(state="thinking")

    async def _listen(self) -> None:
        utterance_id = new_id("utt")
        words = ["what", "failed", "in", "my", "last", "CI", "run"]
        self._utterance = (utterance_id, " ".join(words))
        ticks = 0
        while ticks < 300:  # 15 s safety limit at 20 Hz
            rms = 0.15 + 0.5 * abs(((ticks * 7) % 20) - 10) / 10
            self.publish(
                ev.VoiceLevelEvent(data=ev.VoiceLevelData(rms=round(rms, 3), source="mic"))
            )
            if ticks % 10 == 9 and ticks // 10 < len(words):
                partial = " ".join(words[: ticks // 10 + 1])
                self.publish(
                    ev.SttPartialEvent(
                        data=ev.SttPartialData(utterance_id=utterance_id, text=partial)
                    )
                )
            ticks += 1
            await self.sleep(0.05)
        self.ptt_stop()

    async def _respond(self, utterance: tuple[str, str]) -> None:
        utterance_id, text = utterance
        session = self.find_or_create_session("Voice", "voice")
        message, run = self.start_run(session, text, channel="voice")
        self.publish(
            ev.SttFinalEvent(
                session_id=session.id,
                data=ev.SttFinalData(utterance_id=utterance_id, text=text, message_id=message.id),
            )
        )
        if run.task is not None:
            await asyncio.wait([run.task])
        self.set_voice(state="speaking")
        for tick in range(40):  # ~2 s of TTS
            rms = 0.2 + 0.4 * abs(((tick * 3) % 16) - 8) / 8
            self.publish(
                ev.VoiceLevelEvent(data=ev.VoiceLevelData(rms=round(rms, 3), source="tts"))
            )
            await self.sleep(0.05)
        self.set_voice(state="idle")

    async def voice_cycle(self) -> None:
        self.ptt_start()
        await self.sleep(1.5)
        self.ptt_stop()

    # ------------------------------------------------------------------ briefs

    async def script_brief(self, run: MockRun, kind: str) -> None:
        sections = self.settings.briefs.sections or ["weather", "calendar"]
        lines = {
            "weather": "Weather: 27 °C and clear.",
            "calendar": "Calendar: standup at 10:00 and a design review at 15:00.",
            "email": "Email: 2 unread from VIPs.",
            "github": "GitHub: last CI run on SANTRO failed in tests.",
            "jobs": "Jobs: 3 new postings match “Python”.",
            "todos": "Todos: 4 open, 1 due today.",
        }
        collected: list[str] = []
        for section in sections:
            await self.step(run, "tool", f"Building the {section} section…", delay=0.2)
            collected.append(lines.get(section, f"{section.title()}: nothing new."))
        greeting = "Good morning" if kind == "morning" else "Good evening"
        text = f"{greeting}, {self.settings.user.name}. " + " ".join(collected)
        await self.stream_reply(run, text)
        self.add_notification(
            kind="brief",
            title=f"{kind.title()} brief",
            body="\n".join(collected),
            priority="normal",
            link=None,
            channels=["app", "voice"],
        )

    def add_notification(
        self,
        *,
        kind: NotificationKind,
        title: str,
        body: str,
        priority: Priority,
        link: str | None,
        channels: list[Channel] | None = None,
    ) -> Notification:
        notification = Notification(
            id=new_id("ntf"),
            kind=kind,
            title=title,
            body=body,
            priority=priority,
            link=link,
            created_at=utcnow(),
            read=False,
            delivered_via=channels or ["app"],
        )
        self.notifications[notification.id] = notification
        self.publish(ev.NotificationEvent(data=ev.NotificationData(notification=notification)))
        return notification


# ============================================================================ mock-only bodies


class MockNotify(ContractModel):
    kind: NotificationKind = "system"
    title: str = "Test notification"
    body: str = "This notification came from POST /mock/notify."
    priority: Priority = "normal"
    link: str | None = None
    channels: list[Channel] | None = None  # delivered_via; default app + voice


class MockErrorBody(ContractModel):
    code: ErrorCode = "internal"
    message: str = "Mock error from POST /mock/error"
    run_id: str | None = None


# ============================================================================ app factory


def newest_first[T](items: Iterable[T], key: Callable[[T], datetime]) -> list[T]:
    return sorted(items, key=key, reverse=True)


def create_mock_app(config: MockConfig | None = None) -> FastAPI:
    config = config or MockConfig()
    core = MockCore(config)

    @contextlib.asynccontextmanager
    async def lifespan(_app: FastAPI) -> Any:
        core.setup_token_file()
        yield
        await core.shutdown()

    app = FastAPI(
        title="Santro Core API",
        version=CONTRACT_VERSION,
        description="Santro contract v1 — see contracts/CONTRACT.md.",
        lifespan=lifespan,
    )
    app.state.mock = core

    # ---------------------------------------------------------------- errors & middleware

    @app.exception_handler(MockApiError)
    async def _api_error(_request: Request, exc: MockApiError) -> JSONResponse:
        return error_response(exc.error)

    @app.exception_handler(RequestValidationError)
    async def _validation_error(_request: Request, exc: RequestValidationError) -> JSONResponse:
        details = jsonable_encoder(
            [
                {"loc": list(e.get("loc", ())), "msg": e.get("msg", ""), "type": e.get("type", "")}
                for e in exc.errors()
            ]
        )
        return error_response(
            ApiError(code="validation_error", message="Request validation failed", details=details)
        )

    @app.exception_handler(ValidationError)
    async def _model_error(_request: Request, exc: ValidationError) -> JSONResponse:
        details = jsonable_encoder(
            [{"loc": list(e["loc"]), "msg": e["msg"], "type": e["type"]} for e in exc.errors()]
        )
        return error_response(
            ApiError(code="validation_error", message="Validation failed", details=details)
        )

    @app.exception_handler(StarletteHTTPException)
    async def _http_error(_request: Request, exc: StarletteHTTPException) -> JSONResponse:
        if exc.status_code == 401:
            return error_response(ApiError(code="unauthorized", message="Unauthorized"))
        return error_response(ApiError(code="not_found", message="Not found"))

    app.add_middleware(
        CORSMiddleware,
        allow_origins=CORS_ORIGINS,
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=[CONTRACT_HEADER],
    )
    app.add_middleware(ContractMiddleware)

    # ---------------------------------------------------------------- auth

    def require_token(request: Request) -> None:
        header = request.headers.get("authorization", "")
        scheme, _, token = header.partition(" ")
        if scheme.lower() != "bearer" or token.strip() not in core.tokens:
            raise MockApiError("unauthorized", "Missing or invalid bearer token")

    public = APIRouter(prefix=API_PREFIX, responses=ERROR_RESPONSES)
    api = APIRouter(
        prefix=API_PREFIX, dependencies=[Depends(require_token)], responses=ERROR_RESPONSES
    )
    mock = APIRouter(
        prefix=API_PREFIX + "/mock", dependencies=[Depends(require_token)], include_in_schema=False
    )

    # ---------------------------------------------------------------- health

    @public.get("/health", response_model=Health, tags=["health"])
    async def health() -> Health:
        models = core.settings.models
        return Health(
            status="ok",
            version=MOCK_VERSION,
            contract_version=CONTRACT_VERSION,
            profile=core.settings.profile,
            active_mode=core.active_mode_id(),
            models_loaded=[m for m in (models.main, models.router, models.embed) if m != "rules"],
            voice=core.voice,
            uptime_s=round(time.monotonic() - core.started, 3),
        )

    # ---------------------------------------------------------------- sessions

    @api.post("/sessions", status_code=201, response_model=Session, tags=["sessions"])
    async def create_session(body: SessionCreate | None = None) -> Session:
        body = body or SessionCreate()
        return core.create_session(body.title or "New chat", body.channel or "app")

    @api.get("/sessions", response_model=Page[Session], tags=["sessions"])
    async def list_sessions(limit: LimitQuery = 50, cursor: str | None = None) -> Page[Session]:
        items = newest_first(core.sessions.values(), key=lambda s: s.updated_at)
        return paginate(items, limit, cursor)

    @api.get("/sessions/{session_id}", response_model=Session, tags=["sessions"])
    async def get_session(session_id: str) -> Session:
        return core.get_session(session_id)

    @api.patch("/sessions/{session_id}", response_model=Session, tags=["sessions"])
    async def update_session(session_id: str, body: SessionUpdate) -> Session:
        return core.update_session(session_id, title=body.title)

    @api.delete("/sessions/{session_id}", status_code=204, tags=["sessions"])
    async def delete_session(session_id: str) -> Response:
        core.get_session(session_id)
        for run in core.runs.values():
            if run.session_id == session_id and not run.finished and run.task is not None:
                run.task.cancel()
        del core.sessions[session_id]
        core.messages.pop(session_id, None)
        return Response(status_code=204)

    @api.get("/sessions/{session_id}/messages", response_model=Page[Message], tags=["sessions"])
    async def list_messages(
        session_id: str, limit: LimitQuery = 50, cursor: str | None = None
    ) -> Page[Message]:
        core.get_session(session_id)
        return paginate(core.messages.get(session_id, []), limit, cursor)

    @api.post(
        "/sessions/{session_id}/messages",
        status_code=202,
        response_model=MessageAccepted,
        tags=["sessions"],
    )
    async def post_message(session_id: str, body: MessageCreate) -> MessageAccepted:
        session = core.get_session(session_id)
        message, run = core.start_run(session, body.content, route=body.route_override())
        return MessageAccepted(message=message, run_id=run.id)

    @api.post("/runs/{run_id}/cancel", status_code=202, response_model=RunAccepted, tags=["runs"])
    async def cancel_run(run_id: str) -> RunAccepted:
        run = core.runs.get(run_id)
        if run is None:
            raise MockApiError("not_found", f"Run {run_id} not found")
        if run.finished or run.task is None:
            raise MockApiError("conflict", "Run has already finished")
        run.task.cancel()
        return RunAccepted(run_id=run_id)

    # ---------------------------------------------------------------- approvals & actions

    @api.get("/approvals", response_model=Page[Approval], tags=["approvals"])
    async def list_approvals(
        status: ApprovalStatus | None = None, limit: LimitQuery = 50, cursor: str | None = None
    ) -> Page[Approval]:
        items = [a for a in core.approvals.values() if status is None or a.status == status]
        return paginate(newest_first(items, key=lambda a: a.created_at), limit, cursor)

    @api.post("/approvals/{approval_id}", response_model=Approval, tags=["approvals"])
    async def decide_approval(approval_id: str, body: ApprovalDecision) -> Approval:
        return core.decide(approval_id, body)

    @api.get("/actions", response_model=Page[Action], tags=["actions"])
    async def list_actions(
        session_id: str | None = None,
        run_id: str | None = None,
        tool: str | None = None,
        status: ActionStatus | None = None,
        limit: LimitQuery = 50,
        cursor: str | None = None,
    ) -> Page[Action]:
        items = [
            a
            for a in core.actions.values()
            if (session_id is None or a.session_id == session_id)
            and (run_id is None or a.run_id == run_id)
            and (tool is None or a.tool == tool)
            and (status is None or a.status == status)
        ]
        return paginate(newest_first(items, key=lambda a: a.started_at), limit, cursor)

    # ---------------------------------------------------------------- memory

    def publish_fact(op: Literal["created", "updated", "deleted"], fact: Fact) -> None:
        core.publish(ev.MemoryUpdatedEvent(data=ev.MemoryUpdatedData(op=op, fact=fact)))

    def get_fact(fact_id: str) -> Fact:
        fact = core.facts.get(fact_id)
        if fact is None:
            raise MockApiError("not_found", f"Fact {fact_id} not found")
        return fact

    def ensure_key_free(kind: FactKind, key: str | None, exclude: str | None = None) -> None:
        if kind != "profile" or key is None:
            return
        for other in core.facts.values():
            if other.kind == "profile" and other.key == key and other.id != exclude:
                raise MockApiError("conflict", f"A profile fact with key {key!r} already exists")

    @api.get("/memory/facts", response_model=Page[Fact], tags=["memory"])
    async def list_facts(
        kind: FactKind | None = None,
        q: str | None = None,
        limit: LimitQuery = 50,
        cursor: str | None = None,
    ) -> Page[Fact]:
        needle = q.lower() if q else None
        items = [
            f
            for f in core.facts.values()
            if (kind is None or f.kind == kind)
            and (needle is None or needle in f.content.lower() or needle in (f.key or "").lower())
        ]
        return paginate(newest_first(items, key=lambda f: f.updated_at), limit, cursor)

    @api.post("/memory/facts", status_code=201, response_model=Fact, tags=["memory"])
    async def create_fact(body: FactCreate) -> Fact:
        ensure_key_free(body.kind, body.key)
        now = utcnow()
        fact = Fact(
            id=new_id("fct"),
            kind=body.kind,
            key=body.key,
            content=body.content,
            source="user",
            source_ref=None,
            created_at=now,
            updated_at=now,
        )
        core.facts[fact.id] = fact
        publish_fact("created", fact)
        return fact

    @api.patch("/memory/facts/{fact_id}", response_model=Fact, tags=["memory"])
    async def update_fact(fact_id: str, body: FactUpdate) -> Fact:
        fact = get_fact(fact_id)
        changes = body.model_dump(exclude_unset=True)
        if "key" in changes:
            ensure_key_free(fact.kind, changes["key"], exclude=fact_id)
        if changes.get("content", "") is None:
            raise MockApiError("validation_error", "content cannot be null")
        fact = fact.model_copy(update={**changes, "updated_at": utcnow()})
        core.facts[fact_id] = fact
        publish_fact("updated", fact)
        return fact

    @api.delete("/memory/facts/{fact_id}", status_code=204, tags=["memory"])
    async def delete_fact(fact_id: str) -> Response:
        fact = get_fact(fact_id)
        del core.facts[fact_id]
        publish_fact("deleted", fact)
        return Response(status_code=204)

    # ---------------------------------------------------------------- notifications

    @api.get("/notifications", response_model=Page[Notification], tags=["notifications"])
    async def list_notifications(
        unread: bool | None = None, limit: LimitQuery = 50, cursor: str | None = None
    ) -> Page[Notification]:
        items = [n for n in core.notifications.values() if unread is None or n.read != unread]
        return paginate(newest_first(items, key=lambda n: n.created_at), limit, cursor)

    @api.post(
        "/notifications/{notification_id}/read",
        response_model=Notification,
        tags=["notifications"],
    )
    async def read_notification(notification_id: str) -> Notification:
        notification = core.notifications.get(notification_id)
        if notification is None:
            raise MockApiError("not_found", f"Notification {notification_id} not found")
        notification = notification.model_copy(update={"read": True})
        core.notifications[notification_id] = notification
        return notification

    # ---------------------------------------------------------------- settings & tools

    @api.get("/settings", response_model=Settings, tags=["settings"])
    async def get_settings() -> Settings:
        return core.settings

    @api.patch("/settings", response_model=Settings, tags=["settings"])
    async def patch_settings(body: SettingsPatch) -> Settings:
        previous = core.active_mode_id()
        core.apply_settings(body.model_dump(exclude_unset=True))
        if core.active_mode_id() != previous:
            core.publish_mode(previous, "system")
        return core.settings

    # ---------------------------------------------------------------- voice modes (1.7.0)

    @api.get("/modes", response_model=list[VoiceModeInfo], tags=["modes"])
    async def list_modes() -> list[VoiceModeInfo]:
        return [core.mode_info(mode_id) for mode_id in core.modes.ids()]

    @api.get("/modes/active", response_model=VoiceModeInfo, tags=["modes"])
    async def active_mode() -> VoiceModeInfo:
        return core.mode_info()

    @api.put("/modes/active", response_model=VoiceModeInfo, tags=["modes"])
    async def switch_mode(body: ModeSwitch) -> VoiceModeInfo:
        core.lookup_mode(body.mode)
        info = core.mode_info(body.mode)
        if not info.available:
            raise MockApiError("conflict", f"{info.name} mode can't speak with this voice engine")
        previous = core.active_mode_id()
        if previous == body.mode:
            return info
        core.apply_settings({"modes": {"active": body.mode}})
        return core.publish_mode(previous, body.source or "app")

    @api.patch("/modes/{mode_id}", response_model=VoiceModeInfo, tags=["modes"])
    async def edit_mode(mode_id: str, body: ModePatch) -> VoiceModeInfo:
        core.lookup_mode(mode_id)
        engine = voice_catalog.engine_of(core.settings.models.tts)
        try:
            core.modes.save_override(mode_id, body, engine)
        except ValueError as exc:
            raise MockApiError("validation_error", str(exc).splitlines()[0][:300]) from exc
        if mode_id == core.active_mode_id():
            return core.publish_mode(mode_id, "app")
        return core.mode_info(mode_id)

    @api.post("/modes/{mode_id}/reset", response_model=VoiceModeInfo, tags=["modes"])
    async def reset_mode(mode_id: str) -> VoiceModeInfo:
        core.lookup_mode(mode_id)
        if not core.modes.is_builtin(mode_id):
            raise MockApiError("conflict", f"{mode_id} is a custom mode")
        core.modes.reset(mode_id)
        if mode_id == core.active_mode_id():
            return core.publish_mode(mode_id, "app")
        return core.mode_info(mode_id)

    @api.post(
        "/modes/{mode_id}/preview",
        status_code=202,
        response_model=ModePreviewAccepted,
        tags=["modes"],
    )
    async def preview_mode(mode_id: str, body: ModePreview | None = None) -> ModePreviewAccepted:
        core.lookup_mode(mode_id)
        if not core.voice.running:
            raise MockApiError("conflict", "Voice is not running; POST /voice/start first")
        mode = core.modes.require(mode_id)
        text = (body.text if body and body.text else None) or mode.sample
        core.spawn(core.speak_sample())
        return ModePreviewAccepted(mode=mode_id, text=text)

    @api.get("/tools", response_model=list[Tool], tags=["tools"])
    async def list_tools() -> list[Tool]:
        return sorted(core.tools.values(), key=lambda t: t.name)

    @api.patch("/tools/{name}", response_model=Tool, tags=["tools"])
    async def patch_tool(name: str, body: ToolUpdate) -> Tool:
        tool = core.tools.get(name)
        if tool is None:
            raise MockApiError("not_found", f"Tool {name} not found")
        tool = tool.model_copy(update={"enabled": body.enabled})
        core.tools[name] = tool
        return tool

    # ---------------------------------------------------------------- voice

    @api.post("/voice/start", response_model=VoiceStatus, tags=["voice"])
    async def voice_start() -> VoiceStatus:
        if core.voice.running:
            return core.voice
        return core.set_voice(running=True, state="idle")

    @api.post("/voice/stop", response_model=VoiceStatus, tags=["voice"])
    async def voice_stop() -> VoiceStatus:
        core._stop_voice_activity()
        return core.set_voice(running=False, state="disabled")

    @api.post("/voice/mute", response_model=VoiceStatus, tags=["voice"])
    async def voice_mute() -> VoiceStatus:
        if not core.voice.running:
            raise MockApiError("conflict", "Voice is not running; POST /voice/start first")
        core._stop_voice_activity()
        return core.set_voice(state="muted")

    @api.post("/voice/unmute", response_model=VoiceStatus, tags=["voice"])
    async def voice_unmute() -> VoiceStatus:
        if core.voice.state != "muted":
            return core.voice
        return core.set_voice(state="idle")

    @api.post("/voice/ptt/start", response_model=VoiceStatus, tags=["voice"])
    async def ptt_start() -> VoiceStatus:
        return core.ptt_start()

    @api.post("/voice/ptt/stop", response_model=VoiceStatus, tags=["voice"])
    async def ptt_stop() -> VoiceStatus:
        return core.ptt_stop()

    @api.get("/voice/devices", response_model=VoiceDevices, tags=["voice"])
    async def voice_devices() -> VoiceDevices:
        return MOCK_DEVICES

    @api.get("/voice/voices", response_model=list[VoiceOption], tags=["voice"])
    async def voice_voices(
        engine: Literal["kokoro", "piper"] | None = Query(
            default=None, description="Default: the engine in models.tts (1.7.0)"
        ),
    ) -> list[VoiceOption]:
        """The core's catalog for an engine; the mock has every voice downloaded."""
        in_use = voice_catalog.engine_of(core.settings.models.tts)
        engine = engine or in_use
        current = core.settings.models.tts_voice if engine == in_use else ""
        options = [
            VoiceOption(
                id=v.id,
                name=v.name,
                gender=v.gender,
                accent=v.accent,
                language=v.language,
                engine=engine,
                installed=True,
                current=v.id == current,
            )
            for v in voice_catalog.voices_for(engine)
        ]
        if current and not any(o.current for o in options):
            options.insert(
                0,
                VoiceOption(
                    id=current,
                    name=current,
                    gender=None,
                    accent=None,
                    language=voice_catalog.language_of(current, engine),
                    engine=engine,
                    installed=True,
                    current=True,
                ),
            )
        return options

    # ---------------------------------------------------------------- briefs & kill

    @api.post("/briefs/{kind}/run", status_code=202, response_model=RunAccepted, tags=["briefs"])
    async def run_brief(kind: Literal["morning", "evening"]) -> RunAccepted:
        session = core.find_or_create_session("Briefs", "system")

        async def script(run: MockRun, _content: str) -> None:
            await core.script_brief(run, kind)

        _, run = core.start_run(
            session,
            f"Run the {kind} brief",
            role="system",
            channel="system",
            route="agent",
            script=script,
        )
        return RunAccepted(run_id=run.id)

    @api.post("/kill", response_model=KillResult, tags=["control"])
    async def kill() -> KillResult:
        return await core.kill()

    # ---------------------------------------------------------------- mock-only

    @mock.post("/notify", status_code=201, response_model=Notification)
    async def mock_notify(body: MockNotify | None = None) -> Notification:
        body = body or MockNotify()
        return core.add_notification(
            kind=body.kind,
            title=body.title,
            body=body.body,
            priority=body.priority,
            link=body.link,
            channels=body.channels,
        )

    @mock.post("/voice-cycle", response_model=VoiceStatus)
    async def mock_voice_cycle() -> VoiceStatus:
        if not core.voice.running or core.voice.state == "muted":
            raise MockApiError("conflict", "Voice must be running and unmuted")
        core.spawn(core.voice_cycle())
        return core.voice

    @mock.post("/error", status_code=202, response_model=ev.ErrorData)
    async def mock_error(body: MockErrorBody | None = None) -> ev.ErrorData:
        body = body or MockErrorBody()
        data = ev.ErrorData(code=body.code, message=body.message, run_id=body.run_id)
        core.publish(ev.ErrorEvent(data=data))
        return data

    # ---------------------------------------------------------------- websocket

    @app.websocket(API_PREFIX + "/events")
    async def events(websocket: WebSocket) -> None:
        await websocket.accept()
        if websocket.query_params.get("token") not in core.tokens:
            await websocket.close(code=4401, reason="unauthorized")
            return
        client = Client()
        core.hub.clients.add(client)
        hello = ev.HelloEvent(
            data=ev.HelloData(
                contract_version=CONTRACT_VERSION,
                server_version=MOCK_VERSION,
                voice=core.voice,
                pending_approvals=core.pending_approvals(),
                active_mode=core.mode_info(),
            )
        )
        await websocket.send_text(hello.model_dump_json())

        async def sender() -> None:
            while True:
                raw = await client.queue.get()
                if client.overflowed:
                    await websocket.close(code=1013, reason="client too slow")
                    return
                await websocket.send_text(raw)

        async def receiver() -> None:
            while True:
                try:
                    raw = await asyncio.wait_for(
                        websocket.receive_text(), timeout=config.ws_idle_timeout_s
                    )
                except TimeoutError:
                    await websocket.close(code=1001, reason="idle timeout")
                    return
                try:
                    ClientPing.model_validate_json(raw)
                except ValidationError:
                    error = ev.ErrorEvent(
                        data=ev.ErrorData(
                            code="validation_error",
                            message='Only {"type": "ping"} is accepted from clients',
                            run_id=None,
                        )
                    )
                    client.queue.put_nowait(error.model_dump_json())
                    continue
                client.queue.put_nowait(ev.PongEvent().model_dump_json())

        tasks = [asyncio.ensure_future(sender()), asyncio.ensure_future(receiver())]
        try:
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        except WebSocketDisconnect:
            pass
        finally:
            core.hub.clients.discard(client)
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            if websocket.client_state == WebSocketState.CONNECTED:
                with contextlib.suppress(RuntimeError):
                    await websocket.close()

    app.include_router(public)
    app.include_router(api)
    app.include_router(mock)
    return app


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    merged = dict(base)
    for key, value in override.items():
        if isinstance(merged.get(key), dict) and isinstance(value, dict):
            merged[key] = _deep_merge(merged[key], value)
        else:
            merged[key] = value
    return merged


# ============================================================================ CLI


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Santro contract v1 mock server")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument(
        "--speed",
        type=float,
        default=1.0,
        help="delay multiplier for scripted runs (0.1 = 10x faster)",
    )
    parser.add_argument(
        "--approval-ttl",
        type=float,
        default=300.0,
        help="seconds before a pending approval expires",
    )
    parser.add_argument(
        "--no-token-file",
        action="store_true",
        help="don't write dev-token to SANTRO_HOME/auth_token",
    )
    args = parser.parse_args(argv)
    config = MockConfig(
        speed=args.speed,
        approval_ttl_s=args.approval_ttl,
        write_token_file=not args.no_token_file,
    )
    print(f"Santro mock server · contract {CONTRACT_VERSION} · token {DEV_TOKEN!r}")
    print(
        f"REST http://127.0.0.1:{args.port}{API_PREFIX}  ·  "
        f"WS ws://127.0.0.1:{args.port}{API_PREFIX}/events?token={DEV_TOKEN}"
    )
    # Bind address is fixed by the contract (§0): loopback only.
    uvicorn.run(create_mock_app(config), host="127.0.0.1", port=args.port, log_level="info")


if __name__ == "__main__":
    main()
