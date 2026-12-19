"""The voice state machine: frames in, events out.

```
idle ──wake word──► listening ──VAD end / PTT release──► thinking ──speak──► speaking ──► idle
  ▲                    ▲  │ (no speech within listen_timeout_s → idle)          │
  └────────────────────┼──┘                                                     │
                       └───────────────────── barge-in (user talks over TTS) ◄──┘
muted / disabled: frames are dropped
```

Engines are injected (real or fake), so the whole machine runs in tests without audio
hardware. STT and TTS run in worker threads; the frame loop never blocks.
"""

from __future__ import annotations

import asyncio
import secrets
import time
from collections import deque
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any, Protocol

import numpy as np
import structlog

from voice.audio import FRAME_MS, Float32, Int16, rms_level, to_float
from voice.bargein import BargeInDetector
from voice.capture import AudioSource
from voice.ipc import (
    BargeInEvent,
    ErrorEvent,
    FinalEvent,
    LatencyEvent,
    LevelEvent,
    ModeVoice,
    PartialEvent,
    SpokenEvent,
    StateEvent,
    VoiceConfig,
    VoiceState,
    WakeEvent,
)
from voice.playback import Player
from voice.ptt import PushToTalk
from voice.stt import Transcriber
from voice.vad import Segmenter, SpeechDetector, VadEvent
from voice.voicebank import Rendered, VoiceBank
from voice.wakecheck import strip_wake_phrase

log = structlog.get_logger(__name__)

PREROLL_MS = 320
WAKE_AUDIO_MS = 2500
"""Audio kept while idle, so the wake phrase itself can be transcribed and checked."""
LEVEL_INTERVAL_MS = 64  # ≤ 20 Hz (contract §5)
THINKING_TIMEOUT_S = 45.0


class WakeScorer(Protocol):
    name: str
    threshold: float

    def __call__(self, samples: Int16) -> float: ...

    def reset(self) -> None: ...


@dataclass
class Engines:
    vad: SpeechDetector
    wake: WakeScorer
    stt: Transcriber
    tts: VoiceBank
    player: Player


@dataclass
class _Utterance:
    id: str
    trigger: str  # wake | ptt | barge_in
    started: float
    audio: list[Int16] = field(default_factory=list)
    speech_started: float | None = None
    last_partial: float = 0.0
    partial_text: str = ""
    verify: bool = False
    """The transcript must start with the wake phrase, or the wake word was a false alarm."""


@dataclass(frozen=True)
class _Sentence:
    text: str
    voice: ModeVoice | None = None
    """Speak in this mode instead of the current one (previews)."""
    clear: bool = False
    """No effects (approvals, errors)."""
    earcon: bool = False
    """Play the mode's switch sound instead of speech."""


@dataclass
class _Reply:
    id: str
    sentences: deque[_Sentence] = field(default_factory=deque)
    final: bool = False
    first_audio_logged: bool = False


class VoicePipeline:
    def __init__(
        self,
        config: VoiceConfig,
        engines: Engines,
        publish: Callable[[Any], None],
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.config = config
        self.engines = engines
        self._publish = publish
        self._clock = clock
        self.state: VoiceState = "idle"
        self.segmenter = Segmenter()
        self.bargein = BargeInDetector()
        self.ptt = PushToTalk()
        self._stt_pool = ThreadPoolExecutor(1, thread_name_prefix="stt")
        self._tts_pool = ThreadPoolExecutor(1, thread_name_prefix="tts")
        self._preroll: deque[Int16] = deque(maxlen=PREROLL_MS // FRAME_MS)
        self._wake_audio: deque[Int16] = deque(maxlen=WAKE_AUDIO_MS // FRAME_MS)
        self._verify = config.verify_wake and engines.wake.name == config.wakeword
        self._utterance: _Utterance | None = None
        self._partial_busy = False
        self._listen_deadline = 0.0
        self._thinking_since = 0.0
        self._last_level = 0.0
        self._replies: deque[_Reply] = deque()
        self._speaker: asyncio.Task[None] | None = None
        self._wake_event = asyncio.Event()
        # latency bookkeeping for the current turn
        self._turn_utterance: str | None = None
        self._speech_end: float | None = None
        self._final_sent: float | None = None
        self._stt_ms = 0
        self._first_speak: float | None = None
        self._tasks: set[asyncio.Task[Any]] = set()
        self.mode = config.mode or ModeVoice(engine=config.tts_engine, voice=config.tts_voice)
        self.apply(config)

    # ----------------------------------------------------------------- configuration

    def apply(self, config: VoiceConfig) -> None:
        self.config = config
        self.segmenter = Segmenter(
            threshold=config.vad_threshold, min_silence_ms=config.end_silence_ms
        )
        self.bargein = BargeInDetector(
            threshold=config.barge_in_threshold,
            min_ms=config.barge_in_min_ms,
            grace_ms=config.barge_in_grace_ms,
            enabled=config.barge_in,
        )
        from voice.wakeword import sensitivity_to_threshold

        self.engines.wake.threshold = sensitivity_to_threshold(config.sensitivity)

    # ----------------------------------------------------------------- helpers

    def _ms(self) -> int:
        return int(self._clock() * 1000)

    def _set_state(self, state: VoiceState) -> None:
        if state != self.state:
            self.state = state
            self._publish(StateEvent(state=state))

    def _spawn(self, coro: Any) -> None:
        task = asyncio.ensure_future(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        task.add_done_callback(self._report)

    def _report(self, task: asyncio.Task[Any]) -> None:
        if not task.cancelled() and task.exception() is not None:
            exc = task.exception()
            log.error("voice.task_failed", error=repr(exc))
            self._publish(ErrorEvent(message=f"{type(exc).__name__}: {exc}"))

    def _level(self, samples: Int16 | Float32, source: str) -> None:
        now = self._clock()
        if (now - self._last_level) * 1000 >= LEVEL_INTERVAL_MS:
            self._last_level = now
            self._publish(LevelEvent(rms=rms_level(samples), source=source))  # type: ignore[arg-type]

    # ----------------------------------------------------------------- frame loop

    async def run(self, source: AudioSource) -> None:
        try:
            async for frame in source.frames():
                self.on_frame(frame)
        finally:
            source.close()

    def on_frame(self, frame: Int16) -> None:
        if self.state in ("muted", "disabled"):
            return
        now = self._clock()
        if self.state == "speaking":
            prob = self.engines.vad(frame)
            self._preroll.append(frame)
            if self.bargein.update(prob, self._ms()):
                self._barge_in()
            return
        if self.state == "idle":
            self._preroll.append(frame)
            if self._verify:
                self._wake_audio.append(frame)
            if self.config.ptt_only:
                return
            score = self.engines.wake(frame)
            if score >= self.engines.wake.threshold:
                self._publish(WakeEvent(score=round(score, 3), model=self.engines.wake.name))
                self._begin("wake", verify=self._verify)
            return
        if self.state == "thinking":
            if now - self._thinking_since > THINKING_TIMEOUT_S:
                log.warning("voice.thinking_timeout")
                self._set_state("idle")
            return
        if self.state == "listening" and self._utterance is not None:
            self._listen(frame, now)

    def _begin(self, trigger: str, *, keep_preroll: bool = False, verify: bool = False) -> None:
        now = self._clock()
        self._utterance = _Utterance(
            id=f"utt_{secrets.token_hex(8)}", trigger=trigger, started=now, verify=verify
        )
        self.engines.vad.reset()
        self.segmenter.reset()
        if keep_preroll or verify:
            self._utterance.audio.extend(self._wake_audio if verify else self._preroll)
            self.segmenter.speaking = True
            self._utterance.speech_started = now
        self._preroll.clear()
        self._wake_audio.clear()
        self._listen_deadline = now + self.config.listen_timeout_s
        self._set_state("listening")

    def _listen(self, frame: Int16, now: float) -> None:
        utterance = self._utterance
        assert utterance is not None
        prob = self.engines.vad(frame)
        event = self.segmenter.update(prob)
        if utterance.speech_started is None:
            self._preroll.append(frame)
        else:
            utterance.audio.append(frame)
        self._level(frame, "mic")
        if event is VadEvent.START and utterance.speech_started is None:
            utterance.speech_started = now
            utterance.audio.extend(self._preroll)
            self._preroll.clear()
        ptt = utterance.trigger == "ptt"
        if utterance.speech_started is None:
            if not ptt and now > self._listen_deadline:
                log.info("voice.no_speech", trigger=utterance.trigger)
                self._utterance = None
                self.engines.wake.reset()
                self._set_state("idle")
            return
        if event is VadEvent.END and not ptt:
            self._finalize()
            return
        if now - utterance.speech_started >= self.config.max_utterance_s or (
            ptt and self.ptt.expired(now)
        ):
            self._finalize()
            return
        if (
            not self._partial_busy
            and (now - max(utterance.last_partial, utterance.speech_started)) * 1000
            >= self.config.partial_interval_ms
        ):
            utterance.last_partial = now
            self._partial_busy = True
            self._spawn(self._partial(utterance, np.concatenate(utterance.audio)))

    async def _partial(self, utterance: _Utterance, audio: Int16) -> None:
        loop = asyncio.get_running_loop()
        try:
            text = await loop.run_in_executor(
                self._stt_pool, lambda: self.engines.stt.transcribe(to_float(audio), partial=True)
            )
        finally:
            self._partial_busy = False
        if text and text != utterance.partial_text and self._utterance is utterance:
            utterance.partial_text = text
            self._publish(PartialEvent(utterance_id=utterance.id, text=text))

    def _finalize(self) -> None:
        utterance = self._utterance
        if utterance is None:
            return
        self._utterance = None
        self._speech_end = self._clock()
        self._thinking_since = self._speech_end
        self._set_state("thinking")
        audio = np.concatenate(utterance.audio) if utterance.audio else np.zeros(0, np.int16)
        self._spawn(self._final(utterance, audio))

    async def _final(self, utterance: _Utterance, audio: Int16) -> None:
        loop = asyncio.get_running_loop()
        started = self._clock()
        text = await loop.run_in_executor(
            self._stt_pool, lambda: self.engines.stt.transcribe(to_float(audio), partial=False)
        )
        stt_ms = round((self._clock() - started) * 1000)
        self.engines.wake.reset()
        if not text.strip():
            log.info("voice.empty_utterance", audio_ms=len(audio) // 16)
            if self.state == "thinking":
                self._set_state("idle")
            return
        if utterance.verify:
            command = strip_wake_phrase(text, self.config.wakeword)
            if command is None:
                log.info("voice.wake_rejected", audio_ms=len(audio) // 16)
                if self.state == "thinking":
                    self._set_state("idle")
                return
            if not command:  # only "hey santro": now listen for the request itself
                self._begin("wake")
                return
            text = command
        self._turn_utterance, self._stt_ms = utterance.id, stt_ms
        self._final_sent, self._first_speak = self._clock(), None
        self._publish(
            FinalEvent(
                utterance_id=utterance.id,
                text=text.strip(),
                audio_ms=len(audio) * 1000 // 16_000,
                stt_ms=stt_ms,
            )
        )

    # ----------------------------------------------------------------- speaking

    def speak(
        self,
        text: str,
        reply_id: str,
        final: bool = False,
        *,
        voice: ModeVoice | None = None,
        clear: bool = False,
    ) -> None:
        if self._first_speak is None and self._final_sent is not None:
            self._first_speak = self._clock()
        reply = self._reply_for(reply_id)
        if text.strip():
            reply.sentences.append(_Sentence(text.strip(), voice, clear))
        reply.final = reply.final or final
        self._ensure_speaker()

    def _reply_for(self, reply_id: str) -> _Reply:
        reply = next((r for r in self._replies if r.id == reply_id), None)
        if reply is None:
            reply = _Reply(reply_id)
            self._replies.append(reply)
        return reply

    def set_mode(
        self, mode: ModeVoice, *, announce: str | None = None, earcon: bool = False
    ) -> None:
        """Speak in ``mode`` from the next sentence on (a sentence already playing finishes);
        then play its earcon and say ``announce`` in the new voice."""
        self.mode = mode
        if not announce and not earcon:
            return
        reply = _Reply(f"mode-{mode.id}-{self._ms()}", final=True)
        if earcon:
            reply.sentences.append(_Sentence("", earcon=True))
        if announce:
            reply.sentences.append(_Sentence(announce))
        self._replies.append(reply)
        self._ensure_speaker()

    async def run_tts(self, fn: Callable[..., Any], *args: Any) -> Any:
        """Run ``fn`` in the TTS thread (model loads must not race a synthesis)."""
        return await asyncio.get_running_loop().run_in_executor(self._tts_pool, fn, *args)

    def end_reply(self, reply_id: str) -> None:
        for reply in self._replies:
            if reply.id == reply_id:
                reply.final = True
                break
        else:
            if self.state == "thinking":
                self._set_state("idle")
            return
        self._ensure_speaker()

    def _ensure_speaker(self) -> None:
        if self._speaker is None or self._speaker.done():
            self._speaker = asyncio.ensure_future(self._speak_loop())
            self._speaker.add_done_callback(self._report)

    async def _synth(self, sentence: _Sentence) -> tuple[_Sentence, Rendered]:
        bank = self.engines.tts
        mode = sentence.voice or self.mode
        if sentence.earcon:
            return sentence, bank.earcon(mode)
        rendered = await self.run_tts(
            lambda: bank.render(sentence.text, mode, clear=sentence.clear)
        )
        return sentence, rendered

    def _stale(self, sentence: _Sentence, rendered: Rendered) -> bool:
        """Prefetched in a mode that has since changed: render again before playing."""
        return sentence.voice is None and not sentence.earcon and rendered.key != self.mode.key

    async def _speak_loop(self) -> None:
        """Play queued sentences; synthesize the next one while the current one plays.

        A mode switch takes effect at the next sentence boundary: the sentence playing finishes,
        and a sentence prefetched in the old mode is rendered again in the new one.
        """
        while self._replies:
            reply = self._replies[0]
            pending: asyncio.Task[tuple[_Sentence, Rendered]] | None = None
            interrupted = False
            while True:
                if pending is None:
                    if not reply.sentences:
                        if reply.final:
                            break
                        await asyncio.sleep(0.02)  # wait for the core's next sentence
                        if reply not in self._replies:
                            interrupted = True
                            break
                        continue
                    pending = asyncio.ensure_future(self._synth(reply.sentences.popleft()))
                sentence, rendered = await pending
                pending = None
                if reply not in self._replies:  # stopped while synthesizing
                    interrupted = True
                    break
                if self._stale(sentence, rendered):
                    sentence, rendered = await self._synth(sentence)
                if reply.sentences:
                    pending = asyncio.ensure_future(self._synth(reply.sentences.popleft()))
                if self.state != "speaking":
                    self._set_state("speaking")
                    self.bargein.start_playback(self._ms())
                if not reply.first_audio_logged and not sentence.earcon:
                    reply.first_audio_logged = True
                    self._log_latency(rendered)
                finished = await self.engines.player.play(
                    rendered.audio,
                    rendered.rate,
                    lambda level: self._publish(LevelEvent(rms=level, source="tts")),
                )
                if not finished:
                    interrupted = True
                    if pending is not None:
                        pending.cancel()
                    break
            if self._replies and self._replies[0] is reply:
                self._replies.popleft()
            self._publish(SpokenEvent(reply_id=reply.id, interrupted=interrupted))
            if interrupted:
                return
        self.bargein.stop_playback()
        if self.state == "speaking":
            self._set_state("idle")

    def _log_latency(self, rendered: Rendered) -> None:
        if self._speech_end is None or self._turn_utterance is None:
            return
        now = self._clock()
        event = LatencyEvent(
            utterance_id=self._turn_utterance,
            voice_latency_ms=round((now - self._speech_end) * 1000),
            stt_ms=self._stt_ms,
            core_ms=round(((self._first_speak or now) - (self._final_sent or now)) * 1000),
            tts_ms=rendered.tts_ms,
            fx_ms=rendered.fx_ms,
            mode=self.mode.id,
        )
        log.info("voice.latency", **event.model_dump(exclude={"type"}))
        self._publish(event)
        self._speech_end = self._turn_utterance = None

    def stop_speaking(self) -> bool:
        """Stop playback and drop queued sentences. ``True`` if anything was playing/queued."""
        active = bool(self._replies) or self.engines.player.playing
        self._replies.clear()
        self.engines.player.stop()
        self.bargein.stop_playback()
        if self.state in ("speaking", "thinking"):
            self._set_state("idle")
        return active

    def _barge_in(self) -> None:
        reply_id = self._replies[0].id if self._replies else None
        reaction = self.bargein.reaction_ms or 0
        self._replies.clear()
        self.engines.player.stop()
        self._publish(BargeInEvent(reply_id=reply_id, reaction_ms=reaction))
        log.info("voice.barge_in", reaction_ms=reaction)
        self._begin("barge_in", keep_preroll=True)

    # ----------------------------------------------------------------- commands

    def press(self) -> None:
        if self.state in ("muted", "disabled"):
            return
        if self.state == "speaking":
            self.stop_speaking()
        if self.ptt.press(self._clock()):
            # Holding the key *is* the signal: keep everything from the press on (plus the
            # pre-roll), instead of waiting for the VAD, which can miss a quiet or far microphone.
            self._begin("ptt", keep_preroll=True)

    def release(self) -> None:
        if self.ptt.release() and self._utterance is not None:
            if self._utterance.speech_started is None:
                self._utterance.speech_started = self._clock()
                self._utterance.audio.extend(self._preroll)
            self._finalize()

    def mute(self, muted: bool) -> None:
        if muted:
            self.stop_speaking()
            self._utterance = None
            self._set_state("muted")
        elif self.state == "muted":
            self.engines.wake.reset()
            self._set_state("idle")

    def disable(self) -> None:
        self.stop_speaking()
        self._utterance = None
        self._set_state("disabled")

    def enable(self) -> None:
        if self.state == "disabled":
            self.engines.wake.reset()
            self._set_state("idle")

    async def aclose(self) -> None:
        self.stop_speaking()
        for task in list(self._tasks):
            task.cancel()
        if self._speaker is not None:
            self._speaker.cancel()
        # Wait (off the loop) for a running transcription before freeing the model.
        await asyncio.to_thread(self._stt_pool.shutdown, True, cancel_futures=True)
        self._tts_pool.shutdown(wait=False, cancel_futures=True)
        self.engines.stt.close()
