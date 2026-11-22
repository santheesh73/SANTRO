"""Per-call traces (model, tokens, latency) persisted to the ``traces`` table."""

from __future__ import annotations

import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any, Literal

import structlog
from ulid import ULID

from santro.storage.db import Database
from santro.storage.models import TraceRow

TraceKind = Literal["llm", "tool", "embed", "stt", "tts", "route"]

log = structlog.get_logger(__name__)


def new_trace_id() -> str:
    """Internal id (not part of the contract): ``trc_<ulid>``."""
    return f"trc_{ULID()}"


@dataclass(slots=True)
class TraceSpan:
    """Mutable record filled in while the traced call runs."""

    kind: TraceKind
    name: str
    run_id: str | None = None
    session_id: str | None = None
    model: str | None = None
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    ok: bool = True
    error_code: str | None = None
    meta: dict[str, Any] = field(default_factory=dict)
    latency_ms: int = 0

    def to_row(self) -> TraceRow:
        return TraceRow(
            id=new_trace_id(),
            run_id=self.run_id,
            session_id=self.session_id,
            kind=self.kind,
            name=self.name,
            model=self.model,
            prompt_tokens=self.prompt_tokens,
            completion_tokens=self.completion_tokens,
            latency_ms=self.latency_ms,
            ok=self.ok,
            error_code=self.error_code,
            meta=self.meta,
        )


class TraceRecorder:
    """Writes :class:`TraceSpan` rows. Failures to persist a trace never break the traced call."""

    def __init__(self, db: Database) -> None:
        self._db = db

    async def record(self, span: TraceSpan) -> None:
        try:
            async with self._db.session() as session:
                session.add(span.to_row())
        except Exception:
            log.exception("trace.persist_failed", kind=span.kind, name=span.name)

    @asynccontextmanager
    async def span(
        self,
        kind: TraceKind,
        name: str,
        *,
        run_id: str | None = None,
        session_id: str | None = None,
        model: str | None = None,
    ) -> AsyncIterator[TraceSpan]:
        """Time a block. An exception marks the span failed and propagates."""
        span = TraceSpan(kind=kind, name=name, run_id=run_id, session_id=session_id, model=model)
        started = time.perf_counter()
        try:
            yield span
        except BaseException as exc:
            span.ok = False
            span.error_code = span.error_code or type(exc).__name__
            raise
        finally:
            span.latency_ms = round((time.perf_counter() - started) * 1000)
            await self.record(span)
