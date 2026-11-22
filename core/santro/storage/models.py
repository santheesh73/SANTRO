"""SQLite tables (SQLModel). Every change here needs an Alembic migration (``migrations/``).

Rows convert to contract models with ``to_contract()`` so the API never exposes ORM objects.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import JSON, Column, ForeignKey, Index, String, text
from sqlmodel import Field, SQLModel

from santro.api.schemas import (
    Action,
    ApiError,
    Approval,
    Fact,
    Message,
    MessageMeta,
    Notification,
    Session,
    utcnow,
)
from santro.storage.types import UTCDateTime


def _ts(*, nullable: bool = False, index: bool = False) -> Any:
    column: Column[datetime] = Column(UTCDateTime(), nullable=nullable, index=index)
    if nullable:
        return Field(default=None, sa_column=column)
    return Field(default_factory=utcnow, sa_column=column)


def _json(*, nullable: bool = False) -> Any:
    if nullable:
        return Field(default=None, sa_column=Column(JSON, nullable=True))
    return Field(default_factory=dict, sa_column=Column(JSON, nullable=False))


def _error(raw: dict[str, Any] | None) -> ApiError | None:
    return ApiError.model_validate(raw) if raw else None


class SessionRow(SQLModel, table=True):
    __tablename__ = "sessions"

    id: str = Field(primary_key=True)
    title: str
    channel: str
    created_at: datetime = _ts()
    updated_at: datetime = _ts(index=True)
    message_count: int = 0

    def to_contract(self) -> Session:
        return Session.model_validate(self.model_dump())


class MessageRow(SQLModel, table=True):
    __tablename__ = "messages"
    __table_args__ = (Index("ix_messages_session_created", "session_id", "created_at"),)

    id: str = Field(primary_key=True)
    session_id: str = Field(
        sa_column=Column(String, ForeignKey("sessions.id", ondelete="CASCADE"), nullable=False)
    )
    role: str
    content: str
    run_id: str | None = Field(default=None, index=True)
    created_at: datetime = _ts()
    meta: dict[str, Any] = _json()

    def to_contract(self) -> Message:
        return Message(
            id=self.id,
            session_id=self.session_id,
            role=self.role,  # type: ignore[arg-type]
            content=self.content,
            run_id=self.run_id,
            created_at=self.created_at,
            meta=MessageMeta.model_validate(self.meta),
        )


class RunRow(SQLModel, table=True):
    """One user turn handled end to end (contract ``run_`` ids)."""

    __tablename__ = "runs"

    id: str = Field(primary_key=True)
    session_id: str = Field(
        sa_column=Column(String, ForeignKey("sessions.id", ondelete="CASCADE"), nullable=False)
    )
    message_id: str
    route: str
    channel: str
    status: str = "running"  # running | succeeded | failed | cancelled
    started_at: datetime = _ts(index=True)
    finished_at: datetime | None = _ts(nullable=True)
    duration_ms: int | None = None
    error: dict[str, Any] | None = _json(nullable=True)


class ActionRow(SQLModel, table=True):
    """Audit log of every tool call that went through the gateway."""

    __tablename__ = "actions"

    id: str = Field(primary_key=True)
    run_id: str | None = Field(default=None, index=True)
    session_id: str | None = Field(default=None, index=True)
    tool: str = Field(index=True)
    args: dict[str, Any] = _json()
    tier: str
    untrusted_origin: bool = False
    status: str = Field(default="running", index=True)
    started_at: datetime = _ts(index=True)
    finished_at: datetime | None = _ts(nullable=True)
    duration_ms: int | None = None
    result_summary: str | None = None
    error: dict[str, Any] | None = _json(nullable=True)

    def to_contract(self) -> Action:
        data = self.model_dump()
        data["error"] = _error(self.error)
        return Action.model_validate(data)


class ApprovalRow(SQLModel, table=True):
    __tablename__ = "approvals"

    id: str = Field(primary_key=True)
    run_id: str = Field(index=True)
    session_id: str
    action_id: str
    tool: str
    args: dict[str, Any] = _json()
    tier: str
    untrusted_origin: bool = False
    reason: str
    preview: str | None = None
    voice_allowed: bool
    status: str = Field(default="pending", index=True)
    created_at: datetime = _ts(index=True)
    expires_at: datetime = _ts()
    resolved_by: str | None = None
    note: str | None = None

    def to_contract(self) -> Approval:
        return Approval.model_validate(self.model_dump(exclude={"note"}))


class FactRow(SQLModel, table=True):
    __tablename__ = "facts"
    __table_args__ = (
        Index(
            "ux_facts_profile_key",
            "key",
            unique=True,
            sqlite_where=text("kind = 'profile' AND key IS NOT NULL"),
        ),
    )

    id: str = Field(primary_key=True)
    kind: str = Field(index=True)
    key: str | None = None
    content: str
    source: str
    source_ref: str | None = None
    content_hash: str | None = Field(default=None, index=True)
    created_at: datetime = _ts()
    updated_at: datetime = _ts(index=True)

    def to_contract(self) -> Fact:
        return Fact.model_validate(self.model_dump(exclude={"content_hash"}))


class NotificationRow(SQLModel, table=True):
    __tablename__ = "notifications"

    id: str = Field(primary_key=True)
    kind: str
    title: str
    body: str
    priority: str
    link: str | None = None
    created_at: datetime = _ts(index=True)
    read: bool = Field(default=False, index=True)
    delivered_via: list[str] = Field(default_factory=list, sa_column=Column(JSON, nullable=False))
    dedupe_key: str | None = Field(default=None, index=True)

    def to_contract(self) -> Notification:
        return Notification.model_validate(self.model_dump(exclude={"dedupe_key"}))


class TraceRow(SQLModel, table=True):
    """Timing/token trace for every LLM, tool, embedding and speech call (observability)."""

    __tablename__ = "traces"

    id: str = Field(primary_key=True)
    run_id: str | None = Field(default=None, index=True)
    session_id: str | None = None
    kind: str = Field(index=True)  # llm | tool | embed | stt | tts | route
    name: str
    model: str | None = None
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    latency_ms: int
    ok: bool = True
    error_code: str | None = None
    created_at: datetime = _ts(index=True)
    meta: dict[str, Any] = _json()


class ToolStateRow(SQLModel, table=True):
    """Per-tool user toggles (``PATCH /tools/{name}``)."""

    __tablename__ = "tool_state"

    name: str = Field(primary_key=True)
    enabled: bool = True
    updated_at: datetime = _ts()


class KeyValueRow(SQLModel, table=True):
    """Namespaced persistent key/value store (watcher state, dedupe keys, misc flags)."""

    __tablename__ = "kv_state"

    namespace: str = Field(primary_key=True)
    key: str = Field(primary_key=True)
    value: Any = Field(default=None, sa_column=Column(JSON, nullable=True))
    updated_at: datetime = _ts()


class EpisodeRow(SQLModel, table=True):
    """One finished exchange (episodic memory). Full-text indexed in ``episodes_fts``."""

    __tablename__ = "episodes"

    id: str = Field(primary_key=True)
    session_id: str = Field(index=True)
    run_id: str = Field(index=True)
    created_at: datetime = _ts(index=True)
    user_text: str
    reply: str
    tools: list[str] = Field(default_factory=list, sa_column=Column(JSON, nullable=False))
