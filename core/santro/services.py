"""The core's subsystems, wired once in the app lifespan and injected via ``app.state.services``."""

from __future__ import annotations

import time
from dataclasses import dataclass, field

from santro.api.schemas import Settings
from santro.brain.llm import LLMClient
from santro.bus import EventBus
from santro.config import SantroPaths, SettingsStore
from santro.memory.facts import FactStore
from santro.memory.manager import MemoryManager
from santro.modes import ModeManager
from santro.observability import TraceRecorder
from santro.proactive.engine import ProactiveEngine
from santro.proactive.notifications import NotificationStore
from santro.proactive.notify import Presence
from santro.sessions.manager import SessionManager
from santro.sessions.runs import RunManager
from santro.storage import Database
from santro.tools.actions import ActionLog
from santro.tools.approvals import ApprovalService
from santro.tools.catalog import ToolCatalog
from santro.tools.gateway import ToolGateway
from santro.tools.registry import ToolRegistry
from santro.voice_bridge.client import VoiceBridge


@dataclass(eq=False)
class Services:
    paths: SantroPaths
    token: str
    settings_store: SettingsStore
    db: Database
    bus: EventBus
    traces: TraceRecorder
    sessions: SessionManager
    actions: ActionLog
    approvals: ApprovalService
    runs: RunManager
    facts: FactStore
    notifications: NotificationStore
    tools: ToolCatalog
    voice: VoiceBridge
    proactive: ProactiveEngine
    presence: Presence
    brain_ready: bool
    modes: ModeManager
    llm: LLMClient | None = None
    memory: MemoryManager | None = None
    gateway: ToolGateway | None = None
    registry: ToolRegistry | None = None
    models_loaded: list[str] = field(default_factory=list)
    started: float = field(default_factory=time.monotonic)

    @property
    def settings(self) -> Settings:
        return self.settings_store.settings
