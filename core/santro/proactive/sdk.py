"""Proactive plug-in SDK (contract §7): watchers and brief sections.

```python
from santro.proactive.sdk import (
    BriefContext, BriefSection, NotificationDraft, Watcher, WatcherContext,
)

class JobsWatcher(Watcher):
    name = "jobs"
    default_interval_s = 3600
    async def check(self, ctx: WatcherContext) -> list[NotificationDraft]: ...

# brief section: core/santro/proactive/briefs/sections/<name>.py
async def build(ctx: BriefContext) -> BriefSection | None: ...
```

* A watcher module lives in ``santro/proactive/watchers/<name>.py`` and defines one ``Watcher``
  subclass. It is scheduled every ``settings.watchers.<name>.interval_s`` seconds (or
  ``default_interval_s``) while ``settings.watchers.<name>.enabled``.
* The engine drops drafts whose ``dedupe_key`` it has already seen, then routes the rest by
  priority (see :mod:`santro.proactive.notify`).
* ``ctx.state`` is a persistent key-value store private to the plug-in; ``ctx.call_tool`` runs
  **read-tier** tools only (anything else raises ``PermissionError``).
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, ClassVar, Literal, Protocol

import httpx
from pydantic import BaseModel, ConfigDict, Field
from structlog.stdlib import BoundLogger

from santro.api.schemas import Settings
from santro.api.schemas.models import NotificationKind, Priority

BriefKind = Literal["morning", "evening"]


class NotificationDraft(BaseModel):
    """What a watcher wants to tell the user. ``dedupe_key`` makes it idempotent."""

    model_config = ConfigDict(extra="forbid")

    kind: NotificationKind
    title: str = Field(min_length=1, max_length=200)
    body: str = Field(max_length=4000)
    priority: Priority = "normal"
    link: str | None = None
    dedupe_key: str = Field(min_length=1, max_length=300)


class BriefSection(BaseModel):
    """One part of a brief. ``speakable`` is 1–3 short sentences for text-to-speech."""

    model_config = ConfigDict(extra="forbid")

    name: str
    title: str
    lines: list[str] = Field(default_factory=list)
    speakable: str = ""


class StateStore(Protocol):
    """Persistent key-value store (JSON values), private to one plug-in."""

    async def get(self, key: str, default: Any = None) -> Any: ...

    async def set(self, key: str, value: Any) -> None: ...


ToolCaller = Callable[..., Awaitable[Any]]


@dataclass
class WatcherContext:
    settings: Settings
    http: httpx.AsyncClient
    log: BoundLogger
    state: StateStore
    _call_tool: ToolCaller = field(repr=False)

    async def call_tool(self, name: str, **args: Any) -> Any:
        """Run a **read-tier** tool (e.g. ``github.ci_status``) and return its result."""
        return await self._call_tool(name, **args)


@dataclass
class BriefContext(WatcherContext):
    now: datetime = field(default_factory=lambda: datetime.now(UTC))
    kind: BriefKind = "morning"


class Watcher(ABC):
    """Base class for watchers. Keep ``check`` quick (it times out after 60 s) and idempotent."""

    name: ClassVar[str]
    default_interval_s: ClassVar[int] = 300

    @abstractmethod
    async def check(self, ctx: WatcherContext) -> list[NotificationDraft]: ...
