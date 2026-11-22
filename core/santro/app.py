"""FastAPI app factory and lifespan: start subsystems in order, stop them in reverse."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path

import structlog
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from santro import __version__
from santro.api.errors import ContractMiddleware, install_error_handlers
from santro.api.rest import build_router
from santro.api.schemas import CONTRACT_HEADER, CONTRACT_VERSION
from santro.api.ws import IDLE_TIMEOUT_S
from santro.api.ws import router as ws_router
from santro.bus import EventBus
from santro.config import CoreEnv, SettingsStore, get_paths
from santro.config.token import ensure_token
from santro.memory.facts import FactStore
from santro.observability import TraceRecorder, configure_logging
from santro.proactive.notifications import NotificationStore
from santro.services import Services
from santro.sessions.manager import SessionManager
from santro.sessions.runs import Brain, RunManager, UnavailableBrain
from santro.storage import open_database
from santro.tools.actions import ActionLog
from santro.tools.approvals import DEFAULT_TTL_S, ApprovalService
from santro.tools.catalog import ToolCatalog
from santro.voice_bridge.client import VoiceBridge

CORS_ORIGINS = ["tauri://localhost", "http://tauri.localhost", "http://localhost:1420"]
BRAIN_PENDING = "Santro's brain is not installed yet (arrives in phase P2)."
BRIEFS_PENDING = "Briefs are not available yet (arrive in phase P9)."

log = structlog.get_logger(__name__)


@dataclass(frozen=True, slots=True)
class CoreOptions:
    """Overrides for tests and embedding. ``None`` means "use the environment / default"."""

    home: Path | None = None
    brain: Brain | None = None
    brief_brain: Brain | None = None
    approval_ttl_s: float = DEFAULT_TTL_S
    ws_idle_timeout_s: float = IDLE_TIMEOUT_S
    configure_logs: bool = True


def create_app(options: CoreOptions | None = None) -> FastAPI:
    opts = options or CoreOptions()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        env = CoreEnv()
        paths = get_paths(opts.home or env.home).ensure()
        if opts.configure_logs:
            configure_logging(paths.logs, level=env.log_level, console=env.log_console)
        token = ensure_token(paths.auth_token)
        settings_store = SettingsStore(paths)
        settings_store.load()
        db = await open_database(paths.db)
        bus = EventBus()
        sessions = SessionManager(db, bus)
        actions = ActionLog(db, bus)
        approvals = ApprovalService(db, bus, ttl_s=opts.approval_ttl_s)
        brain = opts.brain or UnavailableBrain(BRAIN_PENDING)
        runs = RunManager(
            db=db,
            bus=bus,
            sessions=sessions,
            actions=actions,
            approvals=approvals,
            settings=lambda: settings_store.settings,
            brain=brain,
        )
        services = Services(
            paths=paths,
            token=token,
            settings_store=settings_store,
            db=db,
            bus=bus,
            traces=TraceRecorder(db),
            sessions=sessions,
            actions=actions,
            approvals=approvals,
            runs=runs,
            facts=FactStore(db, bus),
            notifications=NotificationStore(db, bus),
            tools=ToolCatalog(db),
            voice=VoiceBridge(bus),
            brief_brain=opts.brief_brain or UnavailableBrain(BRIEFS_PENDING),
            brain_ready=not isinstance(brain, UnavailableBrain),
        )
        await runs.recover()
        await approvals.expire_all()  # approvals can't survive a restart: their runs are gone
        app.state.services = services
        app.state.ws_idle_timeout_s = opts.ws_idle_timeout_s
        log.info(
            "core.started",
            version=__version__,
            contract=CONTRACT_VERSION,
            home=str(paths.home),
            profile=services.settings.profile,
        )
        try:
            yield
        finally:
            await runs.shutdown()
            await db.close()
            log.info("core.stopped")

    app = FastAPI(
        title="Santro Core API",
        version=CONTRACT_VERSION,
        description="Santro contract v1 — see contracts/CONTRACT.md.",
        lifespan=lifespan,
    )
    install_error_handlers(app)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=CORS_ORIGINS,
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=[CONTRACT_HEADER],
    )
    app.add_middleware(ContractMiddleware)
    app.include_router(build_router())
    app.include_router(ws_router)
    return app
