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
import re
import secrets
import subprocess
import sys
import threading
import time
from collections.abc import Callable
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

_YES = re.compile(
    r"^(yes|yeah|yep|yup|sure|ok|okay|do it|go ahead|approve[d]?|confirm(ed)?|please do)\b"
)
_NO = re.compile(r"^(no|nope|nah|don'?t|do not|cancel|deny|stop|never mind|reject)\b")


def approval_answer(text: str) -> bool | None:
    """``True`` for yes, ``False`` for no, ``None`` if the utterance is something else."""
    words = re.sub(r"[^\w' ]+", " ", text.lower()).strip()
    if len(words.split()) > 6:
        return None
    if _NO.match(words):
        return False
    if _YES.match(words):
        return True
    return None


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
        if self._req.poll(int(wait_s * 1000)):
            reply: bytes = self._req.recv()
            return reply
        return None

    async def request(self, raw: bytes, wait_s: float) -> bytes | None:
        """The reply, or ``None`` after ``wait_s``."""
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(self._pool, self._request_sync, raw, wait_s)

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
    spoke: bool = False
    muted: bool = False  # after barge-in: the run continues in the app, silently
    clear: bool = False  # no voice-mode effects (errors)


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
        self._voice_runs: set[str] = set()
        self._wanted = False  # the user/settings want voice running (drives restarts)
        self._restarts = 0
        self._starting: asyncio.Lock = asyncio.Lock()
        self._bus_task: asyncio.Task[None] | None = None

    # ----------------------------------------------------------------- wiring

    def attach(
        self, *, runs: RunManager, sessions: SessionManager, approvals: ApprovalService
    ) -> None:
        self._runs, self._sessions, self._approvals = runs, sessions, approvals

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
        try:
            await self.start()
        except SantroError as exc:
            log.warning("voice.autostart_failed", reason=exc.message)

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

    def _spawn(self, coro: Any) -> None:
        task = asyncio.ensure_future(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    # ----------------------------------------------------------------- process

    def _argv(self) -> list[str]:
        if self._command is not None:
            return list(self._command)
        assert self._paths is not None
        return [sys.executable, "-m", "voice", "--log-file", str(self._paths.logs / "voice.jsonl")]

    async def start(self) -> VoiceStatus:
        """Start voice (the user or settings asked): the restart budget starts afresh."""
        status = await self._start()
        self._restarts = 0
        return status

    async def _start(self) -> VoiceStatus:
        self._require_available()
        async with self._starting:
            self._wanted = True
            if self._process is None or self._process.returncode is not None:
                await self._check_models()
                await self._launch()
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

    async def _launch(self) -> None:
        try:
            await self._spawn_process()
        except BaseException:
            # Never leave a half-started process or open ZeroMQ sockets behind.
            await self._terminate()
            raise

    async def _spawn_process(self) -> None:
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
        self._spawn(self._supervise(process))
        reply = await self._send(self._configure_command(), wait_s=COMMAND_TIMEOUT_S)
        if not reply.get("ok"):
            reason = str(reply.get("error") or "The voice process couldn't load its models")
            self._wanted = False
            await self._terminate()
            self._set(available=False, reason=reason)
            raise SantroError("unavailable", reason)
        log.info("voice.started", pid=process.pid)

    def _configure_command(self) -> Any:
        from santro.voice_bridge.config import voice_config
        from voice.ipc import Configure

        assert self._paths is not None and self._settings is not None
        mode = self._modes.voice() if self._modes is not None else None
        return Configure(
            token=self._token, config=voice_config(self._settings(), self._paths, mode=mode)
        )

    async def _supervise(self, process: _Child) -> None:
        launched = time.monotonic()
        code = await process.wait()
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
        if self._restarts >= len(RESTART_BACKOFF_S):
            self._set(reason=f"The voice process keeps exiting (code {code}); see logs/voice.jsonl")
            return
        await asyncio.sleep(RESTART_BACKOFF_S[self._restarts])
        self._restarts += 1
        with contextlib.suppress(SantroError):
            await self._start()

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
    ) -> bool:
        """Speak ``text`` (briefs, notifications). ``False`` if voice isn't running.

        ``clear`` skips the mode's effects (approvals, errors); ``voice`` (a ``ModeVoice``)
        speaks in another mode without switching (previews).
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

    async def _on_utterance(self, utterance_id: str, text: str) -> None:
        if self._runs is None or self._sessions is None:
            return
        session = await self._sessions.find_or_create(VOICE_SESSION, "voice")
        answer = approval_answer(text) if self._pending else None
        if answer is not None and self._approvals is not None:
            approval = next(reversed(self._pending.values()))
            message = await self._sessions.add_message(
                session.id, role="user", content=text, run_id=None, meta=_voice_meta()
            )
            self._publish_final(utterance_id, text, message.id)
            try:
                await self._approvals.decide(approval.id, approve=answer, channel="voice")
            except SantroError as exc:
                await self.say(f"I couldn't record that: {exc.message}")
                return
            self._pending.pop(approval.id, None)
            await self.say("Okay, going ahead." if answer else "Okay, I won't.")
            return
        message, run_id = await self._runs.submit(session.id, text, channel="voice")
        self._voice_runs.add(run_id)
        self._speech[run_id] = _Speech(run_id)
        self._publish_final(utterance_id, text, message.id)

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
            async for event in subscription:
                try:
                    await self._on_bus_event(event)
                except SantroError as exc:
                    log.info("voice.bus_event_skipped", reason=exc.message)
                except Exception as exc:
                    log.warning("voice.bus_event_failed", error=repr(exc)[:300])
        finally:
            self._bus.unsubscribe(subscription)

    async def _on_bus_event(self, event: Any) -> None:
        if isinstance(event, AssistantTokenEvent):
            speech = self._speech.get(event.data.run_id)
            if speech is not None and not speech.muted:
                for sentence in speech.splitter.feed(event.data.delta):
                    speech.spoke = True
                    await self._command_reply("speak", text=sentence, reply_id=speech.reply_id)
        elif isinstance(event, AssistantDoneEvent):
            await self._end_speech(event.data.run_id)
        elif isinstance(event, RunFinishedEvent):
            run_id = event.data.run_id
            speech = self._speech.get(run_id)
            if speech is not None and not speech.spoke and event.data.status == "failed":
                speech.clear = True
                speech.splitter.feed("Sorry, that didn't work.")
            await self._end_speech(run_id)
            self._voice_runs.discard(run_id)
            for approval_id in [a.id for a in self._pending.values() if a.run_id == run_id]:
                self._pending.pop(approval_id, None)
        elif isinstance(event, ApprovalRequestedEvent):
            await self._on_approval(event.data.approval)
        elif isinstance(event, ApprovalResolvedEvent):
            self._pending.pop(event.data.approval.id, None)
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
                clear=speech.clear,
            )
        if not rest:
            await self._command_reply("end_reply", reply_id=speech.reply_id)

    async def _on_approval(self, approval: Approval) -> None:
        if approval.run_id not in self._voice_runs or not self._status.running:
            return
        speech = self._speech.get(approval.run_id)
        if not approval.voice_allowed:
            prompt = "That needs your approval in the Santro app."
        else:
            self._pending[approval.id] = approval
            what = approval.preview or approval.tool
            prompt = f"Before I go ahead: {what}. Should I? Say yes or no."
        if speech is not None and not speech.muted:
            for sentence in speech.splitter.flush():
                speech.spoke = True
                await self._command_reply("speak", text=sentence, reply_id=speech.reply_id)
            speech.spoke = True
            await self._command_reply("speak", text=prompt, reply_id=speech.reply_id, clear=True)
        else:
            await self.say(prompt, clear=True)

    async def _on_settings(self, settings: Settings) -> None:
        if self._blocked is not None:
            return
        if settings.voice.enabled and not self._status.running:
            await self.start()
        elif not settings.voice.enabled and self._status.running:
            await self.stop()
        elif self._status.running:
            await self._send(self._configure_command(), wait_s=COMMAND_TIMEOUT_S)


def _voice_meta() -> Any:
    from santro.api.schemas import MessageMeta

    return MessageMeta(channel="voice")
