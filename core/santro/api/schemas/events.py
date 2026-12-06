"""Contract §5 WebSocket events: one Pydantic model per event type.

Every event shares the envelope ``{v, id, type, ts, session_id, data}``. ``AnyEvent`` is the
discriminated union used for (de)serialization and for ``contracts/events.schema.json``.
"""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import ConfigDict, Field, TypeAdapter

from santro.api.schemas.common import ContractModel, UtcDatetime, new_id, utcnow
from santro.api.schemas.models import (
    Action,
    ApiError,
    Approval,
    Channel,
    ErrorCode,
    Fact,
    Message,
    ModeId,
    Notification,
    Route,
    Session,
    Settings,
    VoiceModeInfo,
    VoiceState,
    VoiceStatus,
)

# ----------------------------------------------------------------------------- payloads


class HelloData(ContractModel):
    contract_version: str
    server_version: str
    voice: VoiceStatus
    pending_approvals: int
    active_mode: VoiceModeInfo


class VoiceStateData(ContractModel):
    state: VoiceState


class VoiceLevelData(ContractModel):
    rms: float = Field(ge=0, le=1)
    source: Literal["mic", "tts"]


class SttPartialData(ContractModel):
    utterance_id: str
    text: str


class SttFinalData(ContractModel):
    utterance_id: str
    text: str
    message_id: str


class RunStartedData(ContractModel):
    run_id: str
    message_id: str
    route: Route
    channel: Channel


StepKind = Literal["recall", "plan", "tool", "reflect"]


class AgentStepData(ContractModel):
    run_id: str
    step_id: str
    kind: StepKind
    text: str


class ToolEventData(ContractModel):
    run_id: str
    action: Action


class ApprovalEventData(ContractModel):
    approval: Approval


class AssistantTokenData(ContractModel):
    run_id: str
    message_id: str
    delta: str


class AssistantDoneData(ContractModel):
    run_id: str
    message: Message


RunStatus = Literal["succeeded", "failed", "cancelled"]


class RunFinishedData(ContractModel):
    run_id: str
    status: RunStatus
    duration_ms: int
    error: ApiError | None


class NotificationData(ContractModel):
    notification: Notification


class MemoryUpdatedData(ContractModel):
    op: Literal["created", "updated", "deleted"]
    fact: Fact


class SettingsUpdatedData(ContractModel):
    settings: Settings


class SessionUpdatedData(ContractModel):
    session: Session


class ErrorData(ContractModel):
    code: ErrorCode
    message: str
    run_id: str | None


class PongData(ContractModel):
    pass


# ----------------------------------------------------------------------------- envelopes


class EventBase(ContractModel):
    # §5: every envelope field is always on the wire, so the published schema requires them.
    model_config = ContractModel.model_config | ConfigDict(
        json_schema_serialization_defaults_required=True
    )

    v: Literal[1] = 1
    id: str = Field(default_factory=lambda: new_id("evt"))
    ts: UtcDatetime = Field(default_factory=utcnow)
    session_id: str | None = None


class HelloEvent(EventBase):
    type: Literal["hello"] = "hello"
    data: HelloData


class VoiceStateEvent(EventBase):
    type: Literal["voice.state"] = "voice.state"
    data: VoiceStateData


class VoiceLevelEvent(EventBase):
    type: Literal["voice.level"] = "voice.level"
    data: VoiceLevelData


class SttPartialEvent(EventBase):
    type: Literal["stt.partial"] = "stt.partial"
    data: SttPartialData


class SttFinalEvent(EventBase):
    type: Literal["stt.final"] = "stt.final"
    data: SttFinalData


class RunStartedEvent(EventBase):
    type: Literal["run.started"] = "run.started"
    data: RunStartedData


class AgentStepEvent(EventBase):
    type: Literal["agent.step"] = "agent.step"
    data: AgentStepData


class ToolStartedEvent(EventBase):
    type: Literal["tool.started"] = "tool.started"
    data: ToolEventData


class ToolFinishedEvent(EventBase):
    type: Literal["tool.finished"] = "tool.finished"
    data: ToolEventData


class ApprovalRequestedEvent(EventBase):
    type: Literal["approval.requested"] = "approval.requested"
    data: ApprovalEventData


class ApprovalResolvedEvent(EventBase):
    type: Literal["approval.resolved"] = "approval.resolved"
    data: ApprovalEventData


class AssistantTokenEvent(EventBase):
    type: Literal["assistant.token"] = "assistant.token"
    data: AssistantTokenData


class AssistantDoneEvent(EventBase):
    type: Literal["assistant.done"] = "assistant.done"
    data: AssistantDoneData


class RunFinishedEvent(EventBase):
    type: Literal["run.finished"] = "run.finished"
    data: RunFinishedData


class NotificationEvent(EventBase):
    type: Literal["notification"] = "notification"
    data: NotificationData


class MemoryUpdatedEvent(EventBase):
    type: Literal["memory.updated"] = "memory.updated"
    data: MemoryUpdatedData


class ModeChangedData(ContractModel):
    previous: ModeId
    mode: VoiceModeInfo
    source: Channel | Literal["auto"]


class ModeChangedEvent(EventBase):
    type: Literal["mode.changed"] = "mode.changed"
    data: ModeChangedData


class SettingsUpdatedEvent(EventBase):
    type: Literal["settings.updated"] = "settings.updated"
    data: SettingsUpdatedData


class SessionUpdatedEvent(EventBase):
    type: Literal["session.updated"] = "session.updated"
    data: SessionUpdatedData


class ErrorEvent(EventBase):
    type: Literal["error"] = "error"
    data: ErrorData


class PongEvent(EventBase):
    type: Literal["pong"] = "pong"
    data: PongData = Field(default_factory=PongData)


AnyEvent = Annotated[
    HelloEvent
    | VoiceStateEvent
    | VoiceLevelEvent
    | SttPartialEvent
    | SttFinalEvent
    | RunStartedEvent
    | AgentStepEvent
    | ToolStartedEvent
    | ToolFinishedEvent
    | ApprovalRequestedEvent
    | ApprovalResolvedEvent
    | AssistantTokenEvent
    | AssistantDoneEvent
    | RunFinishedEvent
    | NotificationEvent
    | MemoryUpdatedEvent
    | SettingsUpdatedEvent
    | ModeChangedEvent
    | SessionUpdatedEvent
    | ErrorEvent
    | PongEvent,
    Field(discriminator="type"),
]

EVENT_ADAPTER: TypeAdapter[AnyEvent] = TypeAdapter(AnyEvent)

EVENT_TYPES: tuple[str, ...] = (
    "hello",
    "voice.state",
    "voice.level",
    "stt.partial",
    "stt.final",
    "run.started",
    "agent.step",
    "tool.started",
    "tool.finished",
    "approval.requested",
    "approval.resolved",
    "assistant.token",
    "assistant.done",
    "run.finished",
    "notification",
    "memory.updated",
    "settings.updated",
    "mode.changed",
    "session.updated",
    "error",
    "pong",
)


class ClientPing(ContractModel):
    """The only client → server message."""

    type: Literal["ping"]


def parse_event(raw: str | bytes) -> AnyEvent:
    """Validate a JSON event from the wire."""
    return EVENT_ADAPTER.validate_json(raw)
