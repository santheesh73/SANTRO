"""Core ↔ voice process bridge.

* **Lifecycle:** spawns ``python -m voice`` with a per-launch token, reads its handshake,
  connects SUB + REQ (127.0.0.1), configures it from settings, and restarts it with backoff if it
  dies. The process exits on its own if the core dies (its stdin closes).
* **Events:** voice ``state/level/partial`` → bus ``voice.state/voice.level/stt.partial``. A
  ``final`` utterance becomes a user message in the "Voice" session plus a run (channel
  ``voice``), then ``stt.final``. The run's streamed tokens are split into sentences and sent
  back to be spoken.
* **Approvals:** while a voice-allowed approval is pending, "yes"/"no" decides it (channel
  ``voice``); anything else is treated as a new request. Dangerous or untrusted-origin approvals
  are never voice-allowed, so Santro asks for the app instead.

Without the ``voice`` extra, voice reports ``available=false`` with a reason and commands that
need the process return ``unavailable``.
"""

from __future__ import annotations

import asyncio
import contextlib
import importlib.util
import json
import os
import secrets
import subprocess
import sys
import threading
import time
from collections.abc import Awaitable, Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

import structlog

from santro.api.errors import SantroError
from santro.api.schemas import Approval, Settings, VoiceDevices, VoiceStatus
from santro.bus import EventBus
from santro.bus.events import (
    ApprovalRequestedEvent,
    ApprovalResolvedEvent,
    AssistantDoneEvent,
    AssistantTokenEvent,
    ErrorData,
    ErrorEvent,
    ModeChangedEvent,
    RunFinishedEvent,
    SettingsUpdatedEvent,
    SttFinalData,
    SttFinalEvent,
    SttPartialData,
    SttPartialEvent,
    VoiceLevelData,
    VoiceLevelEvent,
    VoiceStateData,
    VoiceStateEvent,
)
from santro.config.paths import SantroPaths
from santro.voice_bridge.sentences import SentenceSplitter
from santro.voice_bridge.spoken import (
    approval_answer,
    approval_question,
    failure_line,
    is_unclear_answer,
)

if TYPE_CHECKING:
    from santro.modes import ModeManager
    from santro.sessions.manager import SessionManager
    from santro.sessions.runs import RunManager
    from santro.tools.approvals import ApprovalService

log = structlog.get_logger(__name__)

VOICE_DEPS = ("zmq", "numpy", "onnxruntime")
NO_EXTRA = "Voice needs the voice extra: run `uv sync --extra voice`, then restart Santro."
HANDSHAKE_TIMEOUT_S = 30.0
COMMAND_TIMEOUT_S = 60.0  # configure loads models (several seconds on a cold disk)
RESTART_BACKOFF_S = (1.0, 5.0, 30.0)
STABLE_UPTIME_S = 120.0
"""A voice process that ran this long before exiting gets a fresh restart budget."""
VOICE_SESSION = "Voice"

MAX_REASKS = 2
"""How often an unclear answer to an approval question is asked again."""


class _Child:
    """A child process driven from threads, so it works on any event loop.

    ``asyncio.create_subprocess_exec`` needs the Proactor loop on Windows, but uvicorn runs the
    core on a selector loop there (which ZeroMQ also prefers), so plain ``subprocess`` it is.
    """

    def __init__(self, popen: subprocess.Popen[bytes]) -> None:
        self.popen = popen

    @property
    def pid(self) -> int:
        return self.popen.pid

    @property
    def returncode(self) -> int | None:
        return self.popen.poll()

    async def readline(self, timeout_s: float) -> bytes:
        assert self.popen.stdout is not None
        return await asyncio.wait_for(asyncio.to_thread(self.popen.stdout.readline), timeout_s)

    async def wait(self) -> int:
        return await asyncio.to_thread(self.popen.wait)

    def kill(self) -> None:
        with contextlib.suppress(OSError):
            self.popen.kill()

    def close_pipes(self) -> None:
        for pipe in (self.popen.stdin, self.popen.stdout):
            if pipe is not None:
                with contextlib.suppress(OSError):
                    pipe.close()


class _Link:
    """The core's ZeroMQ client: plain sockets in worker threads, so it runs on any event loop.

    ``zmq.asyncio`` needs tornado on Windows' default Proactor loop; threads need nothing. The
    REQ socket lives in a single-thread executor; the SUB socket in a daemon reader thread that
    hands raw events to the loop. ``close()`` stops both and destroys the context.
    """

    def __init__(self, pub: str, rep: str, on_event: Callable[[bytes], None]) -> None:
        import zmq

        self._zmq = zmq
        self._ctx = zmq.Context()
        self._rep_url = rep
        self._req: Any = None
        self._pool = ThreadPoolExecutor(1, thread_name_prefix="voice-req")
        self._stop = threading.Event()
        self._reader = threading.Thread(
            target=self._read, args=(pub, on_event), name="voice-sub", daemon=True
        )
        self._reader.start()

    def _read(self, pub: str, on_event: Callable[[bytes], None]) -> None:
        zmq = self._zmq
        sub = self._ctx.socket(zmq.SUB)
        sub.setsockopt(zmq.LINGER, 0)
        sub.setsockopt(zmq.SUBSCRIBE, b"")
        sub.connect(pub)
        try:
            while not self._stop.is_set():
                if sub.poll(100):
                    on_event(sub.recv())
        except zmq.ZMQError:  # context terminated during shutdown
            pass
        finally:
            sub.close(linger=0)

    def _request_sync(self, raw: bytes, wait_s: float) -> bytes | None:
        zmq = self._zmq
        if self._req is None:
            self._req = self._ctx.socket(zmq.REQ)
            self._req.setsockopt(zmq.LINGER, 0)
            self._req.setsockopt(zmq.REQ_RELAXED, 1)
            self._req.setsockopt(zmq.REQ_CORRELATE, 1)
            self._req.connect(self._rep_url)
        self._req.send(raw)
        deadline = time.monotonic() + wait_s
        # In slices, so that close() finds this thread free: a socket belongs to one thread.
        while not self._stop.is_set() and (left := deadline - time.monotonic()) > 0:
            if self._req.poll(min(100, int(left * 1000) + 1)):
                reply: bytes = self._req.recv()
                return reply
        return None

    async def request(self, raw: bytes, wait_s: float) -> bytes | None:
        """The reply, or ``None`` after ``wait_s`` or when the link is closed meanwhile."""
        loop = asyncio.get_running_loop()
        try:
            return await loop.run_in_executor(self._pool, self._request_sync, raw, wait_s)
        except (self._zmq.ZMQError, RuntimeError):  # the socket or the thread pool is gone
            return None

    def close(self) -> None:
        """Blocking (≤ ~2 s): call it via ``asyncio.to_thread``."""
        self._stop.set()

        def close_req() -> None:
            if self._req is not None:
                self._req.close(linger=0)
                self._req = None

        with contextlib.suppress(Exception):
            self._pool.submit(close_req).result(timeout=1)
        self._pool.shutdown(wait=False, cancel_futures=True)
        self._reader.join(timeout=1)
        self._ctx.destroy(linger=0)  # closes anything left, then terminates: never blocks


def voice_extra_missing() -> str | None:
    missing = [name for name in VOICE_DEPS if importlib.util.find_spec(name) is None]
    return NO_EXTRA if missing else None


@dataclass
class _Speech:
    """A reply being spoken: the run's tokens, sentence by sentence."""

    reply_id: str
    splitter: SentenceSplitter = field(default_factory=SentenceSplitter)
    muted: bool = False  # after barge-in: the run continues in the app, silently


class VoiceBridge:
    def __init__(
        self,
        bus: EventBus,
        *,
        paths: SantroPaths | None = None,
        settings: Callable[[], Settings] | None = None,
        command: list[str] | None = None,
        reason: str | None = None,
        modes: ModeManager | None = None,
    ) -> None:
        self._bus = bus
        self._modes = modes
        self._paths = paths
        self._settings = settings
        self._command = command
        unavailable = reason or (None if paths is not None else "Voice isn't configured")
        unavailable = unavailable or voice_extra_missing()
        # Permanent (no voice extra) vs. re-checked on every start (models, process errors).
        self._blocked = unavailable
        self._status = VoiceStatus(
            running=False, state="disabled", available=unavailable is None, reason=unavailable
        )
        self._runs: RunManager | None = None
        self._sessions: SessionManager | None = None
        self._approvals: ApprovalService | None = None
        self._process: _Child | None = None
        self._token = ""
        self._link: _Link | None = None
        self._req_lock = asyncio.Lock()
        self._inbox: asyncio.Queue[bytes] | None = None
        self._tasks: set[asyncio.Task[Any]] = set()
        self._speech: dict[str, _Speech] = {}
        self._pending: dict[str, Approval] = {}  # voice-allowed approvals awaiting an answer
        self._questions: dict[str, str] = {}  # reply id of a spoken question → approval id
        self._asked: str | None = None
        """The approval whose question was spoken last: the only one a "yes" can answer."""
        self._heard = False
        """That question was played to its end, not cut off."""
        self._reasks = 0
        self._voice_runs: set[str] = set()
        self._wanted = False  # the user/settings want voice running (drives restarts)
        self._restarts = 0
        self._starting: asyncio.Lock = asyncio.Lock()
        self._bus_task: asyncio.Task[None] | None = None
        self._tell: Callable[[str], Awaitable[object]] | None = None
        self._supervisor: asyncio.Task[Any] | None = None

    # ----------------------------------------------------------------- wiring

    def attach(
        self,
        *,
        runs: RunManager,
        sessions: SessionManager,
        approvals: ApprovalService,
        tell: Callable[[str], Awaitable[object]] | None = None,
    ) -> None:
        """``tell`` shows the user a message on screen: with voice down, Santro can't say it."""
        self._runs, self._sessions, self._approvals = runs, sessions, approvals
        self._tell = tell

    async def startup(self, *, autostart: bool) -> None:
        """Begin following the bus; start the process if settings say voice is enabled."""
        self._bus_task = asyncio.create_task(self._follow_bus(), name="voice:bus")
        settings = self._settings
        if (
            autostart
            and self._blocked is None
            and settings is not None
            and settings().voice.enabled
        ):
            self._spawn(self._autostart())

    async def _autostart(self) -> None:
        self._supervisor = asyncio.current_task()
        try:
            await self.start()
        except SantroError as exc:
            log.warning("voice.autostart_failed", reason=exc.message)
            if self._status.available:  # it crashed; a missing model is shown in the app
                await self._restart(exc.message)

    async def shutdown(self) -> None:
        self._wanted = False
        await self._terminate()
        if self._bus_task is not None:
            self._bus_task.cancel()
            await asyncio.gather(self._bus_task, return_exceptions=True)
        for task in list(self._tasks):
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)

    # ----------------------------------------------------------------- status

    @property
    def status(self) -> VoiceStatus:
        return self._status

    def _require_available(self) -> None:
        if self._blocked is not None:
            raise SantroError("unavailable", self._blocked)

    def _require_running(self) -> None:
        self._require_available()
        if not self._status.running:
            raise SantroError("conflict", "Voice is not running; POST /voice/start first")

    def _set(self, **changes: object) -> VoiceStatus:
        previous = self._status.state
        self._status = self._status.model_copy(update=changes)
        if self._status.state != previous:
            self._bus.publish(VoiceStateEvent(data=VoiceStateData(state=self._status.state)))
        return self._status

    def _spawn(self, coro: Any) -> asyncio.Task[Any]:
        task: asyncio.Task[Any] = asyncio.ensure_future(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    # ----------------------------------------------------------------- process

    def _argv(self) -> list[str]:
        if self._command is not None:
            return list(self._command)
        assert self._paths is not None
        return [sys.executable, "-m", "voice", "--log-file", str(self._paths.logs / "voice.jsonl")]

    async def start(self) -> VoiceStatus:
        """Start voice (the user or settings asked): the restart budget starts afresh."""
        self._require_available()
        self._wanted = True
        status = await self._start()
        self._restarts = 0
        return status

    async def _start(self) -> VoiceStatus:
        async with self._starting:
            self._still_wanted()
            if self._process is not None and self._process.returncode is None:
                return await self._listen()
            await self._check_models()
            await self._terminate()  # what a process that just died left open
            try:
                process, exited = await self._spawn_process()
                self._still_wanted()
                status = await self._listen()
            except BaseException:
                # Never leave a half-started process or open ZeroMQ sockets behind.
                await self._terminate()
                raise
            # Only a process that came up is supervised, so there is one restart loop at most.
            self._supervisor = self._spawn(self._supervise(process, exited))
            log.info("voice.started", pid=process.pid)
            return status

    def _still_wanted(self) -> None:
        if not self._wanted:  # the microphone must stay off
            raise SantroError("conflict", "Voice was stopped while it was starting")

    async def _listen(self) -> VoiceStatus:
        reply = await self._command_reply("start")
        return self._set(
            running=True, available=True, reason=None, state=reply.get("state") or "idle"
        )

    async def _check_models(self) -> None:
        """Refuse fast (no process spawned) when the real engines' models aren't downloaded."""
        if self._command is not None:  # custom command, e.g. --fake engines: no models needed
            return
        from santro.voice_bridge.config import voice_config
        from voice.models import missing

        assert self._paths is not None and self._settings is not None
        absent = await asyncio.to_thread(missing, voice_config(self._settings(), self._paths))
        if absent:
            reason = (
                "Voice models missing: " + ", ".join(absent) + ". "
                "Run `uv run python -m voice setup`."
            )
            self._wanted = False
            self._set(available=False, reason=reason)
            raise SantroError("unavailable", reason)

    async def _spawn_process(self) -> tuple[_Child, asyncio.Future[int]]:
        """A process with its models loaded, and the future that ends when it exits."""
        from voice.ipc import TOKEN_ENV, Handshake

        assert self._paths is not None and self._settings is not None
        self._token = secrets.token_urlsafe(32)
        env = {**os.environ, TOKEN_ENV: self._token, "SANTRO_HOME": str(self._paths.home)}
        self._paths.logs.mkdir(parents=True, exist_ok=True)
        try:
            process = _Child(
                await asyncio.to_thread(
                    subprocess.Popen,  # our own interpreter and module, no shell
                    self._argv(),
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    env=env,
                )
            )
        except OSError as exc:
            raise SantroError("unavailable", f"Couldn't start the voice process: {exc}") from exc
        try:
            line = await process.readline(HANDSHAKE_TIMEOUT_S)
            handshake = Handshake.model_validate_json(line)
        except (TimeoutError, ValueError) as exc:
            process.kill()
            await process.wait()
            process.close_pipes()
            raise SantroError("unavailable", "The voice process didn't start") from exc
        if not handshake.ok:
            await process.wait()
            process.close_pipes()
            reason = handshake.reason or "The voice process refused to start"
            self._set(available=False, reason=reason)
            raise SantroError("unavailable", reason)
        self._process = process
        assert handshake.pub is not None and handshake.rep is not None
        loop = asyncio.get_running_loop()
        inbox: asyncio.Queue[bytes] = asyncio.Queue(maxsize=2000)
        self._inbox = inbox

        def deliver(raw: bytes) -> None:  # from the reader thread
            def put() -> None:
                with contextlib.suppress(asyncio.QueueFull):  # behind: drop (levels are the bulk)
                    inbox.put_nowait(raw)

            with contextlib.suppress(RuntimeError):  # loop closed during shutdown
                loop.call_soon_threadsafe(put)

        self._link = await asyncio.to_thread(_Link, handshake.pub, handshake.rep, deliver)
        self._spawn(self._read_events(inbox))
        exited = asyncio.ensure_future(process.wait())
        reply = await self._configure_new(exited)
        if not reply.get("ok"):
            reason = str(reply.get("error") or "The voice process couldn't load its models")
            self._wanted = False
            self._set(available=False, reason=reason)
            raise SantroError("unavailable", reason)
        return process, exited

    async def _configure_new(self, exited: asyncio.Future[int]) -> dict[str, Any]:
        """The new process's reply to its settings; an error at once if it dies loading models."""
        configured = asyncio.ensure_future(
            self._send(self._configure_command(), wait_s=COMMAND_TIMEOUT_S)
        )
        either: list[asyncio.Future[Any]] = [exited, configured]
        try:
            await asyncio.wait(either, return_when=asyncio.FIRST_COMPLETED)
            if configured.done():
                return configured.result()
            raise SantroError(
                "unavailable",
                f"The voice process stopped while starting (code {exited.result()}); "
                "see logs/voice.jsonl",
            )
        finally:
            configured.cancel()

    def _configure_command(self) -> Any:
        from santro.voice_bridge.config import voice_config
        from voice.ipc import Configure

        assert self._paths is not None and self._settings is not None
        mode = self._modes.voice() if self._modes is not None else None
        return Configure(
            token=self._token, config=voice_config(self._settings(), self._paths, mode=mode)
        )

    async def _supervise(self, process: _Child, exited: asyncio.Future[int]) -> None:
        launched = time.monotonic()
        code = await exited
        if process is not self._process:
            return
        process.close_pipes()
        await self._close_link()
        self._process = None
        self._set(running=False, state="disabled")
        if not self._wanted:
            return
        if time.monotonic() - launched >= STABLE_UPTIME_S:
            self._restarts = 0  # it ran fine for a while: this is a fresh failure
        log.warning("voice.process_exited", code=code, restarts=self._restarts)
        await self._restart(f"The voice process keeps exiting (code {code}); see logs/voice.jsonl")

    async def _restart(self, reason: str) -> None:
        """Try to bring voice back while the budget lasts, then say why it is off."""
        while self._restarts < len(RESTART_BACKOFF_S):
            await asyncio.sleep(RESTART_BACKOFF_S[self._restarts])
            self._restarts += 1
            if self._settled():
                return
            try:
                await self._start()
                return
            except SantroError as exc:
                reason = exc.message
                log.warning("voice.restart_failed", restarts=self._restarts, reason=reason)
            if not self._status.available:  # e.g. a model is missing: trying again won't help
                break
            if self._settled():
                return
        self._set(reason=reason)
        await self._problem(f"{reason.rstrip('.')}. Voice is off until you start it again.")

    def _settled(self) -> bool:
        """Not this supervisor's turn: voice was stopped, or another process came up since."""
        return not self._wanted or self._supervisor is not asyncio.current_task()

    async def _problem(self, message: str) -> None:
        if self._tell is not None:
            try:
                await self._tell(message)
            except Exception as exc:
                log.warning("voice.tell_failed", error=repr(exc)[:200])

    async def _terminate(self) -> None:
        process, self._process = self._process, None
        if process is not None and process.returncode is None:
            with contextlib.suppress(Exception):
                await self._command_reply("shutdown", wait_s=2)
            try:
                await asyncio.wait_for(process.wait(), 3)
            except TimeoutError:
                process.kill()
                await process.wait()
        if process is not None:
            process.close_pipes()
        await self._close_link()

    async def _close_link(self) -> None:
        self._questions, self._asked = {}, None  # their answers can't arrive any more
        inbox, self._inbox = self._inbox, None
        if inbox is not None:
            with contextlib.suppress(asyncio.QueueFull):
                inbox.put_nowait(b"")  # wakes the event reader so it can exit
        link, self._link = self._link, None
        if link is not None:
            await asyncio.to_thread(link.close)

    # ----------------------------------------------------------------- commands

    async def _send(self, command: Any, *, wait_s: float = 10.0) -> dict[str, Any]:
        from voice.ipc import encode_command

        link = self._link
        if link is None:
            raise SantroError("unavailable", "The voice process isn't running")
        async with self._req_lock:
            raw = await link.request(encode_command(command), wait_s)
        if raw is None:
            raise SantroError("timeout", "The voice process didn't answer")
        reply: dict[str, Any] = json.loads(raw)
        return reply

    async def _command_reply(
        self, name: str, *, wait_s: float = 10.0, **fields: Any
    ) -> dict[str, Any]:
        from voice import ipc

        kind = {
            "start": ipc.Start,
            "stop": ipc.Stop,
            "mute": ipc.Mute,
            "ptt": ipc.Ptt,
            "speak": ipc.Speak,
            "end_reply": ipc.EndReply,
            "stop_speaking": ipc.StopSpeaking,
            "set_mode": ipc.SetMode,
            "status": ipc.Status,
            "devices": ipc.Devices,
            "shutdown": ipc.Shutdown,
        }[name]
        reply = await self._send(kind(token=self._token, **fields), wait_s=wait_s)
        if not reply.get("ok"):
            raise SantroError("unavailable", str(reply.get("error") or "voice command failed"))
        if reply.get("state"):
            self._set(state=reply["state"])
        return reply

    async def stop(self) -> VoiceStatus:
        self._wanted = False
        await self._terminate()
        return self._set(running=False, state="disabled")

    async def mute(self) -> VoiceStatus:
        self._require_running()
        await self._command_reply("mute", muted=True)
        return self._status

    async def unmute(self) -> VoiceStatus:
        self._require_running()
        await self._command_reply("mute", muted=False)
        return self._status

    async def ptt_start(self) -> VoiceStatus:
        self._require_running()
        if self._status.state == "muted":
            raise SantroError("conflict", "Voice is muted; POST /voice/unmute first")
        await self._command_reply("ptt", pressed=True)
        return self._status

    async def ptt_stop(self) -> VoiceStatus:
        if not self._status.running:
            return self._status
        await self._command_reply("ptt", pressed=False)
        return self._status

    async def stop_activity(self) -> bool:
        """Kill switch: stop TTS and clear the queue. Returns whether anything was stopped."""
        for speech in self._speech.values():
            speech.muted = True
        if not self._status.running or self._link is None:
            return False
        try:
            reply = await self._command_reply("stop_speaking", wait_s=0.3)
        except SantroError:
            return False
        return bool(reply.get("data", {}).get("stopped"))

    async def say(
        self,
        text: str,
        *,
        reply_id: str | None = None,
        clear: bool = False,
        voice: Any = None,
        listen: bool = False,
    ) -> bool:
        """Speak ``text`` (briefs, notifications). ``False`` if voice isn't running.

        ``clear`` skips the mode's effects (approvals, errors); ``voice`` (a ``ModeVoice``)
        speaks in another mode without switching (previews); ``listen`` opens the microphone for
        an answer when the text has been spoken.
        """
        if not self._status.running:
            return False
        reply_id = reply_id or f"say_{secrets.token_hex(6)}"
        splitter = SentenceSplitter()
        sentences = [*splitter.feed(text), *splitter.flush()]
        for index, sentence in enumerate(sentences):
            await self._command_reply(
                "speak",
                text=sentence,
                reply_id=reply_id,
                final=index == len(sentences) - 1,
                clear=clear,
                voice=voice,
                listen=listen and index == len(sentences) - 1,
            )
        return bool(sentences)

    async def preview(self, voice: Any, text: str) -> None:
        """``POST /modes/{id}/preview``: speak ``text`` in that mode's voice (503 if off)."""
        self._require_running()
        await self.say(text, reply_id=f"preview_{secrets.token_hex(6)}", voice=voice)

    async def _on_mode(self, event: ModeChangedEvent) -> None:
        """Switch the voice process to the new mode at its next sentence boundary.

        A switch made by voice is confirmed by that run's own (spoken) reply; any other switch
        is announced here, in the new voice. Edits of the active mode just reload the voice.
        """
        if self._modes is None or not self._status.running:
            return
        data = event.data
        switched = data.previous != data.mode.id
        mode = self._modes.voice(data.mode.id)
        announce = None
        from santro.proactive.notify import in_quiet_hours  # the proactive package imports us

        settings = self._modes.settings
        quiet = data.source == "auto" and in_quiet_hours(settings)
        if switched and data.source != "voice" and settings.modes.confirm_on_switch and not quiet:
            announce = self._modes.confirmation(data.mode.id)
        if not switched or quiet:
            mode = mode.model_copy(update={"earcon": False})
        await self._command_reply("set_mode", mode=mode, announce=announce)

    async def devices(self) -> VoiceDevices:
        self._require_available()
        if self._status.running:
            data = (await self._command_reply("devices"))["data"]
            return VoiceDevices.model_validate(data)
        try:
            result = await asyncio.to_thread(
                subprocess.run,
                [sys.executable, "-m", "voice", "devices"],
                capture_output=True,
                stdin=subprocess.DEVNULL,
                timeout=15,
                check=False,
            )
            return VoiceDevices.model_validate_json(result.stdout)
        except (subprocess.TimeoutExpired, ValueError, OSError) as exc:
            raise SantroError("unavailable", "Couldn't list audio devices") from exc

    # ----------------------------------------------------------------- voice → core

    async def _read_events(self, inbox: asyncio.Queue[bytes]) -> None:
        from voice.ipc import decode_event

        while self._inbox is inbox:
            raw = await inbox.get()
            if not raw:
                continue
            try:
                event = decode_event(raw)
                await self._on_voice_event(event)
            except Exception as exc:
                log.warning("voice.event_failed", error=repr(exc)[:300])

    async def _on_voice_event(self, event: Any) -> None:
        kind = event.type
        if kind == "state":
            self._set(state=event.state)
        elif kind == "level":
            self._bus.publish(
                VoiceLevelEvent(data=VoiceLevelData(rms=event.rms, source=event.source))
            )
        elif kind == "partial":
            self._bus.publish(
                SttPartialEvent(
                    data=SttPartialData(utterance_id=event.utterance_id, text=event.text)
                )
            )
        elif kind == "final":
            await self._on_utterance(event.utterance_id, event.text)
        elif kind == "barge_in":
            if event.reply_id in self._speech:
                self._speech[event.reply_id].muted = True
            log.info("voice.barge_in", reaction_ms=event.reaction_ms)
        elif kind == "spoken":
            approval_id = self._questions.pop(event.reply_id, None)
            if approval_id in self._pending:
                self._asked, self._heard = approval_id, not event.interrupted
        elif kind == "latency":
            log.info(
                "voice.latency",
                voice_latency_ms=event.voice_latency_ms,
                stt_ms=event.stt_ms,
                core_ms=event.core_ms,
                tts_ms=event.tts_ms,
                utterance_id=event.utterance_id,
            )
        elif kind == "wake":
            log.info("voice.wake", score=event.score, model=event.model)
        elif kind == "error":
            log.warning("voice.error", message=event.message)
            self._bus.publish(
                ErrorEvent(data=ErrorData(code="unavailable", message=event.message, run_id=None))
            )
            await self._problem(event.message)

    async def _on_utterance(self, utterance_id: str, text: str) -> None:
        if self._runs is None or self._sessions is None:
            return
        session = await self._sessions.find_or_create(VOICE_SESSION, "voice")
        approval = self._pending.get(self._asked) if self._asked else None
        if approval is not None and await self._on_answer(session.id, utterance_id, text, approval):
            return
        message, run_id = await self._runs.submit(session.id, text, channel="voice")
        self._voice_runs.add(run_id)
        self._speech[run_id] = _Speech(run_id)
        self._publish_final(utterance_id, text, message.id)

    async def _on_answer(
        self, session_id: str, utterance_id: str, text: str, approval: Approval
    ) -> bool:
        """Handle ``text`` as the answer to ``approval``'s question. ``False``: it is a request."""
        assert self._approvals is not None and self._sessions is not None
        answer = approval_answer(text)
        self._asked = None  # asked again below, or after the request this turns out to be
        if answer is None and not is_unclear_answer(text):
            return False
        message = await self._sessions.add_message(
            session_id, role="user", content=text, run_id=None, meta=_voice_meta()
        )
        self._publish_final(utterance_id, text, message.id)
        if answer and not self._heard:
            await self._ask(approval, "You haven't heard all of it.")
            return True
        if answer is None:
            self._reasks += 1
            if self._reasks > MAX_REASKS:
                self._pending.pop(approval.id, None)
                await self.say("I'll leave that one for you in the app.")
                await self._ask_next()
            else:
                await self._ask(approval, "Sorry, I didn't get that.")
            return True
        self._pending.pop(approval.id, None)
        try:
            await self._approvals.decide(approval.id, approve=answer, channel="voice")
        except SantroError as exc:
            await self.say(f"I couldn't record that: {exc.message}")
        else:
            speech = self._speech.get(approval.run_id)
            if speech is not None:
                speech.muted = False  # they answered, so they want to hear how it went
            await self.say("Okay, going ahead." if answer else "Okay, I won't.")
        await self._ask_next()
        return True

    async def _ask(self, approval: Approval, before: str = "") -> None:
        reply_id = f"ask_{secrets.token_hex(6)}"
        self._questions = {reply_id: approval.id}
        question = f"{before} {approval_question(approval)}".strip()
        if not await self.say(question, reply_id=reply_id, clear=True, listen=True):
            self._questions = {}

    async def _ask_next(self) -> None:
        """Ask about the oldest approval still waiting, one at a time."""
        if self._pending and self._asked is None and not self._questions:
            self._reasks = 0
            await self._ask(next(iter(self._pending.values())))

    def _forget(self, approval_id: str) -> None:
        """This approval is settled (answered elsewhere, expired, or its run ended)."""
        self._pending.pop(approval_id, None)
        self._questions = {r: a for r, a in self._questions.items() if a != approval_id}
        if self._asked == approval_id:
            self._asked = None

    def _publish_final(self, utterance_id: str, text: str, message_id: str) -> None:
        self._bus.publish(
            SttFinalEvent(
                data=SttFinalData(utterance_id=utterance_id, text=text, message_id=message_id)
            )
        )

    # ----------------------------------------------------------------- core → voice

    async def _follow_bus(self) -> None:
        wanted = (
            "assistant.token",
            "assistant.done",
            "run.finished",
            "approval.requested",
            "approval.resolved",
            "settings.updated",
            "mode.changed",
        )
        subscription = self._bus.subscribe(
            predicate=lambda e: getattr(e, "type", "") in wanted, name="voice-bridge"
        )
        try:
            while True:
                try:
                    event = await subscription.get()
                except OverflowError:  # far behind: drop the backlog, not the voice
                    subscription.recover()
                    await self._catch_up()
                    continue
                try:
                    await self._on_bus_event(event)
                except SantroError as exc:
                    log.info("voice.bus_event_skipped", reason=exc.message)
                except Exception as exc:
                    log.warning("voice.bus_event_failed", error=repr(exc)[:300])
        finally:
            self._bus.unsubscribe(subscription)

    async def _catch_up(self) -> None:
        """Events were lost: end the replies being spoken and use the current settings and mode."""
        try:
            for run_id in list(self._speech):
                await self._end_speech(run_id)
            if self._settings is not None and self._status.running:  # never turns the mic on
                await self._on_settings(self._settings())
        except Exception as exc:
            log.warning("voice.catch_up_failed", error=repr(exc)[:300])

    async def _on_bus_event(self, event: Any) -> None:
        if isinstance(event, AssistantTokenEvent):
            speech = self._speech.get(event.data.run_id)
            if speech is not None and not speech.muted:
                for sentence in speech.splitter.feed(event.data.delta):
                    await self._command_reply("speak", text=sentence, reply_id=speech.reply_id)
        elif isinstance(event, AssistantDoneEvent):
            await self._end_speech(event.data.run_id)
        elif isinstance(event, RunFinishedEvent):
            run_id = event.data.run_id
            speech = self._speech.get(run_id)
            muted = speech is not None and speech.muted
            await self._end_speech(run_id)
            if event.data.status == "failed" and run_id in self._voice_runs and not muted:
                await self.say(failure_line(event.data.error), clear=True)
            for approval_id in [a.id for a in self._pending.values() if a.run_id == run_id]:
                self._forget(approval_id)
            if run_id in self._voice_runs:
                self._voice_runs.discard(run_id)
                if event.data.status != "cancelled":  # stopped on purpose: don't start asking
                    await self._ask_next()
        elif isinstance(event, ApprovalRequestedEvent):
            await self._on_approval(event.data.approval)
        elif isinstance(event, ApprovalResolvedEvent):
            if event.data.approval.id in self._pending:
                self._forget(event.data.approval.id)
                if event.data.approval.status != "expired":
                    await self._ask_next()
        elif isinstance(event, SettingsUpdatedEvent):
            await self._on_settings(event.data.settings)
        elif isinstance(event, ModeChangedEvent):
            await self._on_mode(event)

    async def _end_speech(self, run_id: str) -> None:
        speech = self._speech.pop(run_id, None)
        if speech is None or not self._status.running:
            return
        if speech.muted:
            await self._command_reply("end_reply", reply_id=speech.reply_id)
            return
        rest = speech.splitter.flush()
        for index, sentence in enumerate(rest):
            await self._command_reply(
                "speak",
                text=sentence,
                reply_id=speech.reply_id,
                final=index == len(rest) - 1,
            )
        if not rest:
            await self._command_reply("end_reply", reply_id=speech.reply_id)

    async def _on_approval(self, approval: Approval) -> None:
        if approval.run_id not in self._voice_runs or not self._status.running:
            return
        speech = self._speech.get(approval.run_id)
        if speech is not None and not speech.muted:
            for sentence in speech.splitter.flush():
                await self._command_reply("speak", text=sentence, reply_id=speech.reply_id)
            # The run now waits for an answer: end what it said so far, or the question would
            # stay queued behind it.
            await self._command_reply("end_reply", reply_id=speech.reply_id)
        if not approval.voice_allowed:
            await self.say("That needs your approval in the Santro app.", clear=True)
            return
        self._pending[approval.id] = approval
        await self._ask_next()

    async def _on_settings(self, settings: Settings) -> None:
        if self._blocked is not None:
            return
        if settings.voice.enabled and not self._status.running:
            await self.start()
        elif not settings.voice.enabled and (self._wanted or self._status.running):
            await self.stop()  # also when it is starting or waiting to be restarted
        elif self._status.running:
            await self._send(self._configure_command(), wait_s=COMMAND_TIMEOUT_S)


def _voice_meta() -> Any:
    from santro.api.schemas import MessageMeta

    return MessageMeta(channel="voice")
