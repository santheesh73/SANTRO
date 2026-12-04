"""Follow one run's events (contract §5 run ordering) as a few plain updates, for the CLI and the
Telegram bot. ``follow`` ends after ``Finished``, which the core sends exactly once per run."""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass

from santro.api.schemas import Action, Approval, Message
from santro.api.schemas.events import (
    AgentStepEvent,
    ApprovalRequestedEvent,
    ApprovalResolvedEvent,
    AssistantDoneEvent,
    AssistantTokenEvent,
    RunFinishedEvent,
    ToolFinishedEvent,
    ToolStartedEvent,
)
from santro.interfaces.client import EventFeed, run_id_of


@dataclass(frozen=True)
class Token:
    delta: str


@dataclass(frozen=True)
class Step:
    text: str


@dataclass(frozen=True)
class ToolStarted:
    action: Action


@dataclass(frozen=True)
class ToolFinished:
    action: Action


@dataclass(frozen=True)
class ApprovalNeeded:
    approval: Approval


@dataclass(frozen=True)
class ApprovalDone:
    approval: Approval


@dataclass(frozen=True)
class Reply:
    message: Message


@dataclass(frozen=True)
class Finished:
    status: str  # "succeeded" | "failed" | "cancelled"
    error: str | None


Update = (
    Token | Step | ToolStarted | ToolFinished | ApprovalNeeded | ApprovalDone | Reply | Finished
)


async def follow(feed: EventFeed, run_id: str, timeout_s: float = 600.0) -> AsyncIterator[Update]:
    """Updates for ``run_id`` until it finishes. Raises ``TimeoutError`` after ``timeout_s`` of
    silence, and ``CoreError("offline")`` if the connection drops."""
    while True:
        event = await feed.next(timeout_s)
        if run_id_of(event) != run_id:
            continue
        if isinstance(event, AssistantTokenEvent):
            yield Token(event.data.delta)
        elif isinstance(event, AgentStepEvent):
            yield Step(event.data.text)
        elif isinstance(event, ToolStartedEvent):
            yield ToolStarted(event.data.action)
        elif isinstance(event, ToolFinishedEvent):
            yield ToolFinished(event.data.action)
        elif isinstance(event, ApprovalRequestedEvent):
            yield ApprovalNeeded(event.data.approval)
        elif isinstance(event, ApprovalResolvedEvent):
            yield ApprovalDone(event.data.approval)
        elif isinstance(event, AssistantDoneEvent):
            yield Reply(event.data.message)
        elif isinstance(event, RunFinishedEvent):
            error = event.data.error.message if event.data.error else None
            yield Finished(event.data.status, error)
            return


def approvable_here(approval: Approval) -> bool:
    """Whether Telegram or the CLI may approve it (contract §3): ``write`` and not of untrusted
    origin. The core enforces this too; clients check first to explain instead of failing."""
    return approval.tier == "write" and not approval.untrusted_origin
