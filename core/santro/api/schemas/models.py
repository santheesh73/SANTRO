"""Contract §3 data models, mirrored 1:1 as Pydantic v2 models."""

from __future__ import annotations

import re
from typing import Annotated, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import AfterValidator, ConfigDict, Field, JsonValue

from santro.api.schemas.common import ContractModel, UtcDatetime

# ----------------------------------------------------------------------------- enums

Channel = Literal["app", "voice", "telegram", "cli", "system"]
Route = Literal["fast", "agent", "cloud"]
Tier = Literal["read", "safe", "write", "dangerous"]
Profile = Literal["turbo", "balanced", "lite"]
VoiceState = Literal["idle", "listening", "thinking", "speaking", "muted", "disabled"]
ErrorCode = Literal[
    "unauthorized",
    "not_found",
    "validation_error",
    "conflict",
    "unavailable",
    "timeout",
    "cancelled",
    "permission",
    "internal",
]
MessageRole = Literal["user", "assistant", "system", "tool"]
ActionStatus = Literal["running", "succeeded", "failed", "denied", "cancelled"]
ApprovalStatus = Literal["pending", "approved", "denied", "expired"]
ApprovalTier = Literal["write", "dangerous"]
FactKind = Literal["profile", "semantic"]
FactSource = Literal["user", "memory_writer", "ingest"]
NotificationKind = Literal["brief", "ci", "email", "calendar", "job", "reminder", "system"]
Priority = Literal["low", "normal", "high"]
CloudUse = Literal["planning", "long_context"]

TIER_ORDER: dict[str, int] = {"read": 0, "safe": 1, "write": 2, "dangerous": 3}

ERROR_HTTP_STATUS: dict[str, int] = {
    "unauthorized": 401,
    "not_found": 404,
    "validation_error": 422,
    "conflict": 409,
    "unavailable": 503,
    "timeout": 504,
    "cancelled": 499,
    "permission": 403,
    "internal": 500,
}
"""Contract §3: ``ErrorCode`` → HTTP status."""


# ----------------------------------------------------------------------------- errors


def _is_none(value: object) -> bool:
    return value is None


class ApiError(ContractModel):
    code: ErrorCode
    message: str
    details: JsonValue | None = Field(default=None, exclude_if=_is_none)
    """Optional (``details?``): omitted from JSON when absent."""


class ErrorResponse(ContractModel):
    error: ApiError


# ----------------------------------------------------------------------------- health / voice


class VoiceStatus(ContractModel):
    running: bool
    state: VoiceState
    available: bool
    reason: str | None


class AudioDevice(ContractModel):
    id: str
    name: str
    default: bool


class VoiceDevices(ContractModel):
    input: list[AudioDevice]
    output: list[AudioDevice]


VoiceGender = Literal["female", "male"]


TtsEngine = Literal["kokoro", "piper"]


class VoiceOption(ContractModel):
    """A voice for ``models.tts_voice`` (``GET /voice/voices``; 1.6.0, ``language`` 1.7.0)."""

    id: str
    name: str
    gender: VoiceGender | None
    accent: str | None
    language: str
    engine: TtsEngine
    installed: bool
    current: bool


# ----------------------------------------------------------------------------- voice modes (1.7.0)

_MODE_ID = r"^[a-z][a-z0-9_-]{0,31}$"
_HEX = r"^#[0-9a-fA-F]{6}$"
ModeId = Annotated[str, Field(pattern=_MODE_ID, examples=["monster", "light", "normal", "work"])]
"""Built-in: ``monster``, ``light``, ``normal`` (default), ``work``; custom ids are allowed."""
HexColor = Annotated[str, Field(pattern=_HEX, examples=["#22d3ee"])]
Weekday = Literal["mon", "tue", "wed", "thu", "fri", "sat", "sun"]


class ModeTts(ContractModel):
    engine: TtsEngine
    voice: str
    speed: float = Field(ge=0.7, le=1.4)


class ModeFx(ContractModel):
    pitch_semitones: float = Field(0.0, ge=-6, le=6)
    gain_db: float = Field(0.0, ge=-12, le=12)
    low_shelf_db: float = Field(0.0, ge=-12, le=12)
    high_shelf_db: float = Field(0.0, ge=-12, le=12)
    compressor: bool = False
    reverb_mix: float = Field(0.0, ge=0, le=0.3)
    drive_db: float = Field(0.0, ge=0, le=6)


def _three_colors(value: list[str]) -> list[str]:
    if len(value) != 3:
        raise ValueError("orb_palette needs exactly 3 colours")
    return value


OrbPalette = Annotated[
    list[HexColor],
    AfterValidator(_three_colors),
    Field(description="Exactly 3 colours", examples=[["#22d3ee", "#0e7490", "#cffafe"]]),
]
"""Checked by a validator, not ``minItems``, so REST and event types are both ``string[]``."""


class ModeUi(ContractModel):
    accent: HexColor
    orb_palette: OrbPalette
    icon: str


class VoiceModeInfo(ContractModel):
    """A voice mode: how Santro sounds (voice, speed, effects) and talks (wording)."""

    id: ModeId
    name: str
    tagline: str
    builtin: bool
    overridden: bool
    tts: ModeTts
    fx: ModeFx
    ui: ModeUi
    available: bool
    warnings: list[str]


class Health(ContractModel):
    status: Literal["ok", "degraded", "starting"]
    version: str
    contract_version: str
    profile: Profile
    models_loaded: list[str]
    voice: VoiceStatus
    uptime_s: float
    active_mode: ModeId


# ----------------------------------------------------------------------------- sessions


class Session(ContractModel):
    id: str
    title: str
    channel: Channel
    created_at: UtcDatetime
    updated_at: UtcDatetime
    message_count: int = Field(ge=0)


class MessageMeta(ContractModel):
    """Open-ended metadata; the named keys are typed, extras are allowed.

    Absent keys are omitted from JSON (contract: ``route?``, ``model?``, ``channel?``, ``mode?``).
    """

    model_config = ConfigDict(extra="allow")

    route: Route | None = Field(default=None, exclude_if=_is_none)
    model: str | None = Field(default=None, exclude_if=_is_none)
    channel: Channel | None = Field(default=None, exclude_if=_is_none)
    mode: ModeId | None = Field(default=None, exclude_if=_is_none)


class Message(ContractModel):
    id: str
    session_id: str
    role: MessageRole
    content: str
    run_id: str | None
    created_at: UtcDatetime
    meta: MessageMeta = Field(default_factory=MessageMeta)


# ----------------------------------------------------------------------------- actions & approvals


class Action(ContractModel):
    id: str
    run_id: str | None
    session_id: str | None
    tool: str
    args: dict[str, JsonValue]
    tier: Tier
    untrusted_origin: bool
    status: ActionStatus
    started_at: UtcDatetime
    finished_at: UtcDatetime | None
    duration_ms: int | None
    result_summary: str | None = Field(max_length=280)
    error: ApiError | None


class Approval(ContractModel):
    id: str
    run_id: str
    session_id: str
    action_id: str
    tool: str
    args: dict[str, JsonValue]
    tier: ApprovalTier
    untrusted_origin: bool
    reason: str
    preview: str | None
    voice_allowed: bool
    status: ApprovalStatus
    created_at: UtcDatetime
    expires_at: UtcDatetime
    resolved_by: Channel | None


# ------------------------------------------------------------ memory / notifications / tools


class Fact(ContractModel):
    id: str
    kind: FactKind
    key: str | None
    content: str
    source: FactSource
    source_ref: str | None
    created_at: UtcDatetime
    updated_at: UtcDatetime


class Notification(ContractModel):
    id: str
    kind: NotificationKind
    title: str
    body: str
    priority: Priority
    link: str | None
    created_at: UtcDatetime
    read: bool
    delivered_via: list[Channel]


class Tool(ContractModel):
    name: str
    server: str
    description: str
    tier: Tier
    untrusted_output: bool
    enabled: bool
    input_schema: dict[str, JsonValue]


# ----------------------------------------------------------------------------- settings

_HHMM = re.compile(r"^(?:[01]\d|2[0-3]):[0-5]\d$")


def _valid_hhmm(value: str) -> str:
    if not _HHMM.match(value):
        raise ValueError("time must be HH:MM (24h)")
    return value


def _valid_timezone(value: str) -> str:
    try:
        ZoneInfo(value)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ValueError(f"unknown IANA timezone: {value!r}") from exc
    return value


HHMM = Annotated[str, AfterValidator(_valid_hhmm), Field(examples=["23:00"])]
TimeZoneName = Annotated[str, AfterValidator(_valid_timezone), Field(examples=["Asia/Kolkata"])]


class UserSettings(ContractModel):
    name: str = "Santheesh"
    city: str | None = None
    latitude: float | None = Field(default=None, ge=-90, le=90)
    longitude: float | None = Field(default=None, ge=-180, le=180)
    timezone: TimeZoneName = "UTC"


class ModelSettings(ContractModel):
    main: str
    router: str
    embed: str
    stt: str
    tts: str
    tts_voice: str


def _default_cloud_use() -> list[CloudUse]:
    return ["planning", "long_context"]


class CloudSettings(ContractModel):
    enabled: bool = False
    provider: Literal["gemini"] | None = None
    model: str | None = None
    use_for: list[CloudUse] = Field(default_factory=_default_cloud_use)


class VoiceSettings(ContractModel):
    enabled: bool = True
    wakeword: Literal["hey_santro"] = "hey_santro"
    sensitivity: float = Field(default=0.5, ge=0, le=1)
    barge_in: bool = True
    ptt_only: bool = False
    input_device: str | None = None
    output_device: str | None = None


class QuietHoursSettings(ContractModel):
    enabled: bool = True
    start: HHMM = "23:00"
    end: HHMM = "07:00"


class BriefSettings(ContractModel):
    morning_enabled: bool = True
    morning_time: HHMM = "08:00"
    evening_enabled: bool = False
    evening_time: HHMM = "21:00"
    sections: list[str] = Field(
        default_factory=lambda: ["weather", "calendar", "email", "github", "jobs", "todos"]
    )


class TelegramSettings(ContractModel):
    enabled: bool = False
    allowed_chat_id: int | None = None


class GithubCiWatcherSettings(ContractModel):
    enabled: bool = False
    repos: list[str] = Field(default_factory=list)
    interval_s: int = Field(default=300, ge=30)


class EmailVipWatcherSettings(ContractModel):
    enabled: bool = False
    senders: list[str] = Field(default_factory=list)
    interval_s: int = Field(default=300, ge=30)


class CalendarWatcherSettings(ContractModel):
    enabled: bool = False
    lead_minutes: int = Field(default=10, ge=0, le=1440)


class JobsWatcherSettings(ContractModel):
    enabled: bool = False
    feeds: list[str] = Field(default_factory=list)
    keywords: list[str] = Field(default_factory=list)
    locations: list[str] = Field(default_factory=list)
    interval_s: int = Field(default=3600, ge=60)


class WatcherSettings(ContractModel):
    github_ci: GithubCiWatcherSettings = Field(default_factory=GithubCiWatcherSettings)
    email_vip: EmailVipWatcherSettings = Field(default_factory=EmailVipWatcherSettings)
    calendar: CalendarWatcherSettings = Field(default_factory=CalendarWatcherSettings)
    jobs: JobsWatcherSettings = Field(default_factory=JobsWatcherSettings)


class IngestSettings(ContractModel):
    folders: list[str] = Field(default_factory=list)


class FsSettings(ContractModel):
    allowed_roots: list[str] = Field(
        default_factory=lambda: ["~/Documents", "~/Desktop", "~/Downloads"]
    )


class ShellSettings(ContractModel):
    allowlist: list[str] = Field(
        default_factory=lambda: ["git", "python", "uv", "node", "npm", "pnpm"]
    )


class ModeRule(ContractModel):
    """Auto-switch: ``mode`` from ``start`` to ``end`` (local time) on ``days``."""

    mode: ModeId
    days: list[Weekday] = Field(min_length=1)
    start: HHMM
    end: HHMM


class AutoSwitchSettings(ContractModel):
    enabled: bool = False
    rules: list[ModeRule] = Field(default_factory=list)


class ModeSettings(ContractModel):
    active: ModeId = "normal"
    confirm_on_switch: bool = True
    earcons: bool = True
    auto_switch: AutoSwitchSettings = Field(default_factory=AutoSwitchSettings)


class Settings(ContractModel):
    """Effective user settings (contract §3).

    ``profile`` and ``models`` have no static defaults: they are resolved from
    ``benchmark.json`` and the §10 profile table by :mod:`santro.config.settings`.
    """

    user: UserSettings = Field(default_factory=UserSettings)
    profile: Profile
    models: ModelSettings
    cloud: CloudSettings = Field(default_factory=CloudSettings)
    voice: VoiceSettings = Field(default_factory=VoiceSettings)
    quiet_hours: QuietHoursSettings = Field(default_factory=QuietHoursSettings)
    briefs: BriefSettings = Field(default_factory=BriefSettings)
    telegram: TelegramSettings = Field(default_factory=TelegramSettings)
    watchers: WatcherSettings = Field(default_factory=WatcherSettings)
    ingest: IngestSettings = Field(default_factory=IngestSettings)
    fs: FsSettings = Field(default_factory=FsSettings)
    shell: ShellSettings = Field(default_factory=ShellSettings)
    modes: ModeSettings = Field(default_factory=ModeSettings)
