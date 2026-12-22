"""The voice process side of :mod:`voice.ipc`: binds PUB + REP on 127.0.0.1, builds engines on
``configure``, and dispatches commands to the :class:`~voice.pipeline.VoicePipeline`."""

from __future__ import annotations

import asyncio
import contextlib
import hmac
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import structlog

from voice import __version__
from voice.audio import Int16
from voice.capture import AudioSource, MicCapture, WavCapture, list_devices, refresh_devices
from voice.ipc import (
    HOST,
    Configure,
    Devices,
    EndReply,
    ErrorEvent,
    Handshake,
    ModeVoice,
    Mute,
    Ptt,
    Reply,
    SetMode,
    Shutdown,
    Speak,
    Start,
    Status,
    Stop,
    StopSpeaking,
    VoiceConfig,
    decode_command,
    encode_event,
)
from voice.pipeline import Engines, VoicePipeline
from voice.voicebank import SynthFactory, VoiceBank

log = structlog.get_logger(__name__)

MIC_RETRY_S = 5.0
MIC_STEADY_S = 30.0
"""A microphone that worked this long and stops is worth a new message."""


@dataclass
class FakeOptions:
    """``--fake``: deterministic engines for tests and demos (no models, no audio devices)."""

    input_wavs: list[Path] = field(default_factory=list)
    transcripts: list[str] = field(default_factory=list)
    speed: float = 1.0
    wake_after_frames: int = 3


class FakeWake:
    """Fires once after each reset, on the ``after``-th frame that isn't silent (stands in for
    the wake word)."""

    name = "fake"
    threshold = 0.5

    def __init__(self, after: int) -> None:
        self.after = after
        self._count = 0

    def __call__(self, samples: Int16) -> float:
        if not samples.any():
            return 0.0
        self._count += 1
        return 1.0 if self._count == self.after else 0.0

    def reset(self) -> None:
        self._count = 0


def config_mode(config: VoiceConfig) -> ModeVoice:
    """The mode to speak in: ``config.mode``, else the plain configured voice."""
    return config.mode or ModeVoice(engine=config.tts_engine, voice=config.tts_voice)


def synth_factory(config: VoiceConfig, fake: FakeOptions | None) -> SynthFactory:
    """Builds the engine for a mode's voice (Kokoro loads with the mode's first voice)."""
    model_dir = Path(config.model_dir)

    def build(mode: ModeVoice) -> Any:
        if fake is not None:
            from voice.tts import FakeTTS

            return FakeTTS(voice=mode.voice)
        from voice.tts import KokoroTTS, PiperTTS

        if mode.engine == "kokoro":
            first = mode.blend[0].voice if mode.blend else mode.voice
            return KokoroTTS(first, model_dir=model_dir, profile=config.profile)
        return PiperTTS(mode.voice, model_dir=model_dir)

    return build


def build_bank(config: VoiceConfig, fake: FakeOptions | None) -> VoiceBank:
    """A voice bank with the configured mode already loaded (raises if it can't be)."""
    bank = VoiceBank(synth_factory(config, fake))
    bank.preload(config_mode(config))
    return bank


def build_engines(config: VoiceConfig, fake: FakeOptions | None) -> Engines:
    from voice.vad import SileroVAD

    if fake is not None:
        from voice.playback import FakePlayer
        from voice.stt import FakeSTT

        return Engines(
            vad=SileroVAD(),
            wake=FakeWake(fake.wake_after_frames),
            stt=FakeSTT(list(fake.transcripts)),
            tts=build_bank(config, fake),
            player=FakePlayer(speed=fake.speed),
        )
    from voice.models import missing
    from voice.playback import SoundDevicePlayer
    from voice.stt import WhisperSTT
    from voice.wakeword import WakeWordDetector, resolve_models

    absent = missing(config)
    if absent:
        raise FileNotFoundError(
            "Voice models missing: " + ", ".join(absent) + ". Run `uv run python -m voice setup`."
        )
    model_dir = Path(config.model_dir)
    tts = build_bank(config, None)
    return Engines(
        vad=SileroVAD(),
        wake=WakeWordDetector(
            resolve_models(model_dir, Path(config.wakeword_dir), config.wakeword)
        ),
        stt=WhisperSTT(
            config.stt_model,
            model_dir=model_dir,
            device=config.stt_device,
            compute_type=config.stt_compute,
            language=config.language,
        ),
        tts=tts,
        player=SoundDevicePlayer(config.output_device),
    )


class VoiceServer:
    def __init__(self, token: str, fake: FakeOptions | None = None) -> None:
        import zmq
        import zmq.asyncio

        self._token = token
        self._fake = fake
        self._ctx = zmq.asyncio.Context()
        self._pub = self._ctx.socket(zmq.PUB)
        self._pub.setsockopt(zmq.SNDHWM, 1000)
        self._pub.setsockopt(zmq.LINGER, 0)
        self._rep = self._ctx.socket(zmq.REP)
        self._rep.setsockopt(zmq.LINGER, 0)
        pub_port = self._pub.bind_to_random_port(f"tcp://{HOST}")
        rep_port = self._rep.bind_to_random_port(f"tcp://{HOST}")
        self.handshake = Handshake(
            ok=True,
            pub=f"tcp://{HOST}:{pub_port}",
            rep=f"tcp://{HOST}:{rep_port}",
            version=__version__,
        )
        self.pipeline: VoicePipeline | None = None
        self._source: AudioSource | None = None
        self._capture: asyncio.Task[None] | None = None
        self._stopping = asyncio.Event()

    def publish(self, event: Any) -> None:
        import zmq

        with contextlib.suppress(zmq.Again):  # subscriber is behind: drop (levels are the bulk)
            self._pub.send(encode_event(event), flags=zmq.NOBLOCK)

    # -- lifecycle ---------------------------------------------------------------------

    def _open_source(self, config: VoiceConfig) -> AudioSource:
        if self._fake is not None:
            return WavCapture(*self._fake.input_wavs, speed=self._fake.speed)
        return MicCapture(config.input_device)

    def _start_capture(self) -> None:
        if self.pipeline is None or (self._capture is not None and not self._capture.done()):
            return
        self._capture = asyncio.ensure_future(self._listen(self.pipeline))

    async def _listen(self, pipeline: VoicePipeline) -> None:
        """Feed the microphone to the pipeline. If it goes away, say so once and keep trying."""
        reported = False
        while True:
            opened = time.monotonic()
            try:
                self._source = self._open_source(pipeline.config)
                await pipeline.run(self._source)
                return  # only a fake source ends
            except Exception as exc:
                if not reported or time.monotonic() - opened >= MIC_STEADY_S:
                    log.error("voice.capture_failed", error=repr(exc)[:300])
                    self.publish(
                        ErrorEvent(
                            message=f"The microphone stopped working ({exc}). Check that it is "
                            "plugged in; Santro listens again as soon as it is back."
                        )
                    )
                reported = True
            await asyncio.sleep(MIC_RETRY_S)
            if not pipeline.engines.player.playing:
                with contextlib.suppress(Exception):
                    self._refresh_devices()

    def _refresh_devices(self) -> None:
        if self._fake is None:
            refresh_devices()

    def _stop_capture(self) -> None:
        if self._source is not None:
            self._source.close()
        if self._capture is not None:
            self._capture.cancel()
        self._capture = self._source = None

    async def _configure(self, config: VoiceConfig) -> None:
        if self.pipeline is None:
            engines = await asyncio.to_thread(build_engines, config, self._fake)
            self.pipeline = VoicePipeline(config, engines, self.publish)
            return
        current = self.pipeline.config
        if (config.model_dir, config.profile) != (current.model_dir, current.profile):
            self.pipeline.engines.tts = await asyncio.to_thread(build_bank, config, self._fake)
            self.pipeline.set_mode(config_mode(config))
        elif config_mode(config).key != self.pipeline.mode.key:
            await self._set_mode(config_mode(config))
        restart = config.input_device != current.input_device
        self.pipeline.apply(config)
        if restart and self._capture is not None:
            self._stop_capture()
            self._start_capture()

    async def _set_mode(
        self, mode: ModeVoice, *, announce: str | None = None, earcon: bool = False
    ) -> None:
        """Load the voice first: if it fails (not downloaded), the old one keeps speaking and
        the command reports why. The switch then happens at the next sentence boundary."""
        assert self.pipeline is not None
        await self.pipeline.run_tts(self.pipeline.engines.tts.preload, mode)
        self.pipeline.set_mode(mode, announce=announce, earcon=earcon)
        log.info("voice.mode_set", mode=mode.id, engine=mode.engine, voice=mode.voice)

    # -- commands ----------------------------------------------------------------------

    async def handle(self, command: Any) -> Reply:
        if not hmac.compare_digest(command.token, self._token):
            return Reply(ok=False, error="bad token")
        if isinstance(command, Configure):
            await self._configure(command.config)
            return self._reply()
        if isinstance(command, Devices):
            return Reply(ok=True, data=await asyncio.to_thread(list_devices))
        if isinstance(command, Shutdown):
            self._stopping.set()
            return self._reply()
        pipeline = self.pipeline
        if pipeline is None:
            return Reply(ok=False, error="not configured")
        if isinstance(command, Start):
            pipeline.enable()
            self._start_capture()
        elif isinstance(command, Stop):
            pipeline.disable()
            self._stop_capture()
        elif isinstance(command, Mute):
            pipeline.mute(command.muted)
        elif isinstance(command, Ptt):
            pipeline.press() if command.pressed else pipeline.release()
        elif isinstance(command, Speak):
            if command.voice is not None:
                await pipeline.run_tts(pipeline.engines.tts.preload, command.voice)
            pipeline.speak(
                command.text,
                command.reply_id,
                command.final,
                voice=command.voice,
                clear=command.clear,
                listen=command.listen,
            )
        elif isinstance(command, SetMode):
            await self._set_mode(
                command.mode, announce=command.announce, earcon=command.mode.earcon
            )
        elif isinstance(command, EndReply):
            pipeline.end_reply(command.reply_id)
        elif isinstance(command, StopSpeaking):
            return self._reply(stopped=pipeline.stop_speaking())
        elif not isinstance(command, Status):  # pragma: no cover - exhaustive
            return Reply(ok=False, error="unknown command")
        return self._reply()

    def _reply(self, **data: Any) -> Reply:
        state = self.pipeline.state if self.pipeline is not None else "disabled"
        return Reply(ok=True, state=state, data=data)

    async def serve(self) -> None:
        import zmq
        import zmq.asyncio

        poller = zmq.asyncio.Poller()
        poller.register(self._rep, zmq.POLLIN)
        try:
            while not self._stopping.is_set():
                if not dict(await poller.poll(200)):
                    continue
                raw = await self._rep.recv()
                try:
                    reply = await self.handle(decode_command(raw))
                except Exception as exc:  # bad JSON, engine load failure …
                    log.warning("voice.command_failed", error=repr(exc)[:300])
                    reply = Reply(ok=False, error=f"{type(exc).__name__}: {exc}")
                await self._rep.send(reply.model_dump_json().encode())
        finally:
            await self.aclose()

    async def aclose(self) -> None:
        self._stop_capture()
        if self.pipeline is not None:
            await self.pipeline.aclose()
        self._ctx.destroy(linger=0)
