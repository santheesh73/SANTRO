"""Core ↔ voice protocol over ZeroMQ on 127.0.0.1 (pure pydantic: the core imports it without
the heavy voice dependencies; ``zmq`` is imported only by the transport classes).

* **REP** (voice binds, core sends ``Command`` and waits for a ``Reply``). Every command carries
  the per-launch token from ``SANTRO_VOICE_TOKEN``; anything else is refused.
* **PUB** (voice binds, core subscribes): ``Event`` messages, one JSON object per frame.
* **Handshake**: on start the voice process prints one JSON line on stdout,
  ``{"ok": true, "pub": "tcp://127.0.0.1:…", "rep": "tcp://127.0.0.1:…"}`` or
  ``{"ok": false, "reason": "…"}``, then logs only to stderr.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field

TOKEN_ENV = "SANTRO_VOICE_TOKEN"  # noqa: S105 - the variable name, not a secret
HOST = "127.0.0.1"

VoiceState = Literal["idle", "listening", "thinking", "speaking", "muted", "disabled"]


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class _Frozen(_Model):
    model_config = ConfigDict(extra="forbid", frozen=True)  # hashable: used as cache keys


class FxConfig(_Frozen):
    """Effects after synthesis (``voice/fx.py``); all zero = only the clipping guard."""

    pitch_semitones: float = Field(0.0, ge=-6, le=6)
    gain_db: float = Field(0.0, ge=-12, le=12)
    low_shelf_db: float = Field(0.0, ge=-12, le=12)
    high_shelf_db: float = Field(0.0, ge=-12, le=12)
    compressor: bool = False
    reverb_mix: float = Field(0.0, ge=0, le=0.3)
    drive_db: float = Field(0.0, ge=0, le=6)

    @property
    def neutral(self) -> bool:
        return self == FxConfig()


class BlendWeight(_Frozen):
    voice: str
    weight: float = Field(gt=0, le=1)


class ModeVoice(_Frozen):
    """How one voice mode sounds, resolved by the core (the voice process never reads settings)."""

    id: str = "normal"
    engine: Literal["kokoro", "piper"] = "piper"
    voice: str = "en_GB-alan-medium"
    blend: tuple[BlendWeight, ...] = Field(default=(), max_length=4)
    """Kokoro only: a weighted mix of voice styles (``voice`` is then just a label)."""
    speed: float = Field(1.0, ge=0.7, le=1.4)
    fx: FxConfig = Field(default_factory=FxConfig)
    earcon: bool = False

    @property
    def key(self) -> tuple[object, ...]:
        """Identifies the rendered sound: audio made with another key must be re-rendered."""
        return (
            self.engine,
            self.voice,
            tuple((b.voice, b.weight) for b in self.blend),
            self.speed,
            self.fx,
        )


class VoiceConfig(_Model):
    """Everything the voice process needs, derived by the core from ``Settings`` + profile."""

    profile: Literal["turbo", "balanced", "lite"] = "lite"
    wakeword: str = "hey_santro"
    sensitivity: float = Field(0.5, ge=0, le=1)
    barge_in: bool = True
    ptt_only: bool = False
    verify_wake: bool = True
    """With a trained wake word, drop utterances whose transcript does not start with it."""
    stt_model: str = "base"
    stt_device: Literal["auto", "cpu", "cuda"] = "cpu"
    stt_compute: str = "int8"
    language: str | None = None
    tts_engine: Literal["kokoro", "piper"] = "piper"
    tts_voice: str = "en_GB-alan-medium"
    mode: ModeVoice | None = None
    """The active voice mode; ``None`` = ``tts_engine``/``tts_voice`` with no effects."""
    input_device: str | None = None
    output_device: str | None = None
    model_dir: str = ""
    wakeword_dir: str = ""
    # Tuning (echo safety, endpointing); defaults documented in docs/VOICE.md.
    vad_threshold: float = Field(0.5, ge=0.05, le=0.95)
    barge_in_threshold: float = Field(0.85, ge=0.05, le=0.99)
    barge_in_min_ms: int = Field(96, ge=32, le=1000)
    barge_in_grace_ms: int = Field(300, ge=0, le=2000)
    end_silence_ms: int = Field(700, ge=200, le=3000)
    listen_timeout_s: float = Field(6.0, ge=1, le=30)
    max_utterance_s: float = Field(30.0, ge=2, le=120)
    partial_interval_ms: int = Field(500, ge=200, le=5000)


# ----------------------------------------------------------------------------- commands


class _Cmd(_Model):
    token: str


class Start(_Cmd):
    cmd: Literal["start"] = "start"


class Stop(_Cmd):
    cmd: Literal["stop"] = "stop"


class Mute(_Cmd):
    cmd: Literal["mute"] = "mute"
    muted: bool = True


class Ptt(_Cmd):
    cmd: Literal["ptt"] = "ptt"
    pressed: bool


class Speak(_Cmd):
    """Queue one sentence of a reply. ``final`` marks the reply's last sentence.

    ``voice`` speaks this sentence in another mode (previews); ``clear`` skips the effects so
    approvals and errors stay easy to understand in every mode.
    """

    cmd: Literal["speak"] = "speak"
    text: str = Field(max_length=4000)
    reply_id: str
    final: bool = False
    voice: ModeVoice | None = None
    clear: bool = False


class SetMode(_Cmd):
    """Switch voice mode at the next sentence boundary; then play the earcon and ``announce``."""

    cmd: Literal["set_mode"] = "set_mode"
    mode: ModeVoice
    announce: str | None = Field(default=None, max_length=300)


class EndReply(_Cmd):
    """The reply ``reply_id`` has no more sentences (or nothing to say): go back to idle."""

    cmd: Literal["end_reply"] = "end_reply"
    reply_id: str


class StopSpeaking(_Cmd):
    cmd: Literal["stop_speaking"] = "stop_speaking"


class Configure(_Cmd):
    cmd: Literal["configure"] = "configure"
    config: VoiceConfig


class Status(_Cmd):
    cmd: Literal["status"] = "status"


class Devices(_Cmd):
    cmd: Literal["devices"] = "devices"


class Shutdown(_Cmd):
    cmd: Literal["shutdown"] = "shutdown"


Command = Annotated[
    Start
    | Stop
    | Mute
    | Ptt
    | Speak
    | EndReply
    | StopSpeaking
    | SetMode
    | Configure
    | Status
    | Devices
    | Shutdown,
    Field(discriminator="cmd"),
]


class CommandEnvelope(_Model):
    command: Command


class Reply(_Model):
    ok: bool
    state: VoiceState | None = None
    error: str | None = None
    data: dict[str, Any] = Field(default_factory=dict)


# ----------------------------------------------------------------------------- events


class StateEvent(_Model):
    type: Literal["state"] = "state"
    state: VoiceState


class LevelEvent(_Model):
    type: Literal["level"] = "level"
    rms: float = Field(ge=0, le=1)
    source: Literal["mic", "tts"]


class WakeEvent(_Model):
    type: Literal["wake"] = "wake"
    score: float
    model: str


class PartialEvent(_Model):
    type: Literal["partial"] = "partial"
    utterance_id: str
    text: str


class FinalEvent(_Model):
    type: Literal["final"] = "final"
    utterance_id: str
    text: str
    audio_ms: int
    stt_ms: int


class BargeInEvent(_Model):
    type: Literal["barge_in"] = "barge_in"
    reply_id: str | None
    reaction_ms: int


class SpokenEvent(_Model):
    """A reply finished playing (``interrupted`` after barge-in or stop_speaking)."""

    type: Literal["spoken"] = "spoken"
    reply_id: str
    interrupted: bool


class LatencyEvent(_Model):
    """End of user speech → first reply audio, per turn (``voice_latency_ms``)."""

    type: Literal["latency"] = "latency"
    utterance_id: str
    voice_latency_ms: int
    stt_ms: int
    core_ms: int
    tts_ms: int
    fx_ms: int = 0
    mode: str = "normal"


class ErrorEvent(_Model):
    type: Literal["error"] = "error"
    message: str


Event = Annotated[
    StateEvent
    | LevelEvent
    | WakeEvent
    | PartialEvent
    | FinalEvent
    | BargeInEvent
    | SpokenEvent
    | LatencyEvent
    | ErrorEvent,
    Field(discriminator="type"),
]


class EventEnvelope(_Model):
    event: Event


class Handshake(_Model):
    ok: bool
    pub: str | None = None
    rep: str | None = None
    reason: str | None = None
    version: str | None = None


def encode_event(event: Any) -> bytes:
    return EventEnvelope(event=event).model_dump_json().encode()


def decode_event(raw: bytes) -> Any:
    return EventEnvelope.model_validate_json(raw).event


def encode_command(command: Any) -> bytes:
    return CommandEnvelope(command=command).model_dump_json().encode()


def decode_command(raw: bytes) -> Any:
    return CommandEnvelope.model_validate_json(raw).command
