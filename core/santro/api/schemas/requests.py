"""Request/response bodies for contract §4, plus ``Page<T>`` and the deep-partial settings patch."""

from __future__ import annotations

from typing import Literal

from pydantic import Field

from santro.api.schemas.common import ContractModel
from santro.api.schemas.models import (
    HHMM,
    Channel,
    CloudUse,
    FactKind,
    HexColor,
    Message,
    ModeId,
    ModeRule,
    OrbPalette,
    Profile,
    Route,
    TimeZoneName,
)


class Page[T](ContractModel):
    items: list[T]
    next_cursor: str | None


# ----------------------------------------------------------------------------- sessions & runs


class SessionCreate(ContractModel):
    title: str | None = Field(default=None, max_length=200)
    channel: Channel | None = None


class SessionUpdate(ContractModel):
    title: str = Field(min_length=1, max_length=200)


class MessageCreate(ContractModel):
    content: str = Field(min_length=1, max_length=32_000)
    mode: Literal["auto", "fast", "agent", "cloud"] | None = None

    def route_override(self) -> Route | None:
        """The forced route, or ``None`` for automatic routing."""
        if self.mode is None or self.mode == "auto":
            return None
        return self.mode


class MessageAccepted(ContractModel):
    message: Message
    run_id: str


class RunAccepted(ContractModel):
    run_id: str


# ------------------------------------------------------------ approvals / memory / tools


DecisionChannel = Literal["app", "telegram", "cli"]


class ApprovalDecision(ContractModel):
    decision: Literal["approve", "deny"]
    note: str | None = Field(default=None, max_length=1000)
    # Where the decision was made (contract §4). Only "app" may approve dangerous actions or
    # ones of untrusted origin; the Telegram bot and the CLI say who they are.
    channel: DecisionChannel | None = None  # None = "app"


class FactCreate(ContractModel):
    kind: FactKind
    content: str = Field(min_length=1, max_length=4000)
    key: str | None = Field(default=None, max_length=100)


class FactUpdate(ContractModel):
    content: str | None = Field(default=None, min_length=1, max_length=4000)
    key: str | None = Field(default=None, max_length=100)


class ToolUpdate(ContractModel):
    enabled: bool


class KillResult(ContractModel):
    cancelled_runs: int
    cancelled_actions: int
    voice_stopped: bool


# ------------------------------------------------------------ settings deep-partial
# Mirrors santro.api.schemas.models.Settings with every field optional. Only the keys a
# client sends are applied (``model_dump(exclude_unset=True)``); unknown keys are rejected.


class UserSettingsPatch(ContractModel):
    name: str | None = None
    city: str | None = None
    latitude: float | None = Field(default=None, ge=-90, le=90)
    longitude: float | None = Field(default=None, ge=-180, le=180)
    timezone: TimeZoneName | None = None


class ModelSettingsPatch(ContractModel):
    main: str | None = None
    router: str | None = None
    embed: str | None = None
    stt: str | None = None
    tts: str | None = None
    tts_voice: str | None = None


class CloudSettingsPatch(ContractModel):
    enabled: bool | None = None
    provider: Literal["gemini"] | None = None
    model: str | None = None
    use_for: list[CloudUse] | None = None


class VoiceSettingsPatch(ContractModel):
    enabled: bool | None = None
    wakeword: Literal["hey_santro"] | None = None
    sensitivity: float | None = Field(default=None, ge=0, le=1)
    barge_in: bool | None = None
    ptt_only: bool | None = None
    input_device: str | None = None
    output_device: str | None = None


class QuietHoursSettingsPatch(ContractModel):
    enabled: bool | None = None
    start: HHMM | None = None
    end: HHMM | None = None


class BriefSettingsPatch(ContractModel):
    morning_enabled: bool | None = None
    morning_time: HHMM | None = None
    evening_enabled: bool | None = None
    evening_time: HHMM | None = None
    sections: list[str] | None = None


class TelegramSettingsPatch(ContractModel):
    enabled: bool | None = None
    allowed_chat_id: int | None = None


class GithubCiWatcherSettingsPatch(ContractModel):
    enabled: bool | None = None
    repos: list[str] | None = None
    interval_s: int | None = Field(default=None, ge=30)


class EmailVipWatcherSettingsPatch(ContractModel):
    enabled: bool | None = None
    senders: list[str] | None = None
    interval_s: int | None = Field(default=None, ge=30)


class CalendarWatcherSettingsPatch(ContractModel):
    enabled: bool | None = None
    lead_minutes: int | None = Field(default=None, ge=0, le=1440)


class JobsWatcherSettingsPatch(ContractModel):
    enabled: bool | None = None
    feeds: list[str] | None = None
    keywords: list[str] | None = None
    locations: list[str] | None = None
    interval_s: int | None = Field(default=None, ge=60)


class WatcherSettingsPatch(ContractModel):
    github_ci: GithubCiWatcherSettingsPatch | None = None
    email_vip: EmailVipWatcherSettingsPatch | None = None
    calendar: CalendarWatcherSettingsPatch | None = None
    jobs: JobsWatcherSettingsPatch | None = None


class IngestSettingsPatch(ContractModel):
    folders: list[str] | None = None


class FsSettingsPatch(ContractModel):
    allowed_roots: list[str] | None = None


class ShellSettingsPatch(ContractModel):
    allowlist: list[str] | None = None


class AutoSwitchSettingsPatch(ContractModel):
    enabled: bool | None = None
    rules: list[ModeRule] | None = None


class ModeSettingsPatch(ContractModel):
    active: ModeId | None = None
    confirm_on_switch: bool | None = None
    earcons: bool | None = None
    auto_switch: AutoSwitchSettingsPatch | None = None


class SettingsPatch(ContractModel):
    user: UserSettingsPatch | None = None
    profile: Profile | None = None
    models: ModelSettingsPatch | None = None
    cloud: CloudSettingsPatch | None = None
    voice: VoiceSettingsPatch | None = None
    quiet_hours: QuietHoursSettingsPatch | None = None
    briefs: BriefSettingsPatch | None = None
    telegram: TelegramSettingsPatch | None = None
    watchers: WatcherSettingsPatch | None = None
    ingest: IngestSettingsPatch | None = None
    fs: FsSettingsPatch | None = None
    shell: ShellSettingsPatch | None = None
    modes: ModeSettingsPatch | None = None


# ----------------------------------------------------------------------------- voice modes (1.7.0)


class ModeSwitch(ContractModel):
    """``PUT /modes/active``."""

    mode: ModeId
    source: Channel | None = None


class ModeTtsPatch(ContractModel):
    voice: str | None = None
    speed: float | None = Field(default=None, ge=0.7, le=1.4)


class ModeFxPatch(ContractModel):
    pitch_semitones: float | None = Field(default=None, ge=-6, le=6)
    gain_db: float | None = Field(default=None, ge=-12, le=12)
    low_shelf_db: float | None = Field(default=None, ge=-12, le=12)
    high_shelf_db: float | None = Field(default=None, ge=-12, le=12)
    compressor: bool | None = None
    reverb_mix: float | None = Field(default=None, ge=0, le=0.3)
    drive_db: float | None = Field(default=None, ge=0, le=6)


class ModeUiPatch(ContractModel):
    accent: HexColor | None = None
    orb_palette: OrbPalette | None = None
    icon: str | None = None


class ModePatch(ContractModel):
    """``PATCH /modes/{id}``: writes a user override. ``tts.voice`` is for the engine in use."""

    name: str | None = Field(default=None, min_length=1, max_length=40)
    tagline: str | None = Field(default=None, max_length=120)
    tts: ModeTtsPatch | None = None
    fx: ModeFxPatch | None = None
    ui: ModeUiPatch | None = None


class ModePreview(ContractModel):
    """``POST /modes/{id}/preview``: speak ``text`` (or the mode's sample line) in that mode."""

    text: str | None = Field(default=None, min_length=1, max_length=300)


class ModePreviewAccepted(ContractModel):
    mode: ModeId
    text: str
