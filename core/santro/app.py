"""FastAPI app factory and lifespan: start subsystems in order, stop them in reverse."""

from __future__ import annotations

import asyncio
import sqlite3
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import structlog
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from santro import __version__
from santro.api.errors import ContractMiddleware, install_error_handlers
from santro.api.rest import build_router
from santro.api.schemas import CONTRACT_HEADER, CONTRACT_VERSION, utcnow
from santro.api.ws import IDLE_TIMEOUT_S
from santro.api.ws import router as ws_router
from santro.brain.brain import SantroBrain
from santro.brain.fake_llm import FakeLLM, FakeScript, ScriptedFakeLLM
from santro.brain.llm import LLMClient
from santro.brain.titles import Titler
from santro.bus import EventBus
from santro.config import CoreEnv, SantroPaths, SettingsStore, get_paths
from santro.config.token import ensure_token
from santro.memory.embeddings import CachedEmbedder, Embedder, HashingEmbedder, OllamaEmbedder
from santro.memory.facts import FactStore
from santro.memory.manager import MemoryManager
from santro.modes import ModeManager, ModeRegistry
from santro.observability import TraceRecorder, configure_logging
from santro.proactive.engine import ProactiveEngine
from santro.proactive.notifications import NotificationStore
from santro.proactive.notify import NotificationRouter, Presence
from santro.proactive.sdk import NotificationDraft
from santro.services import Services
from santro.sessions.manager import SessionManager
from santro.sessions.runs import Brain, RunManager, UnavailableBrain
from santro.storage import open_database
from santro.storage.backup import backup_database
from santro.tools.actions import ActionLog
from santro.tools.approvals import DEFAULT_TTL_S, ApprovalService
from santro.tools.catalog import ToolCatalog
from santro.tools.gateway import ToolGateway
from santro.tools.local import LocalTools
from santro.tools.registry import ServerSpec, ToolRegistry, discover_servers
from santro.tools.types import ToolExecutor
from santro.voice_bridge.client import VoiceBridge
from santro.voice_bridge.voices import VoiceSwitcher

CORS_ORIGINS = ["tauri://localhost", "http://tauri.localhost", "http://localhost:1420"]

log = structlog.get_logger(__name__)


@dataclass(frozen=True, slots=True)
class CoreOptions:
    """Overrides for tests and embedding. ``None`` means "use the environment / default"."""

    home: Path | None = None
    brain: Brain | None = None
    """Replace the whole brain (contract tests use a scripted one)."""
    fake_llm: FakeLLM | None = None
    """Keep the real brain but run it on this scripted model (tests, demos)."""
    tools: ToolExecutor | None = None
    """Extra in-process tools (tests). Production tools are MCP servers."""
    tool_servers: list[ServerSpec] | None = None
    """MCP tool servers to run (default: discover ``santro.tools.servers``)."""
    embedder: Embedder | None = None
    """Override the embedding model (tests use the offline hashing embedder)."""
    ingest: bool = True
    """Watch ``settings.ingest.folders`` (tests switch it off unless they test ingest)."""
    approval_ttl_s: float = DEFAULT_TTL_S
    ws_idle_timeout_s: float = IDLE_TIMEOUT_S
    configure_logs: bool = True
    voice_command: list[str] | None = None
    """Override the voice process command line (tests run ``python -m voice --fake …``)."""


async def _open_checkpointer(stack: AsyncExitStack, paths: SantroPaths) -> Any:
    import aiosqlite
    from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

    conn = await aiosqlite.connect(paths.checkpoints)
    stack.push_async_callback(conn.close)
    saver = AsyncSqliteSaver(conn)
    await saver.setup()
    return saver


SHUTDOWN_STEP_S = 10.0


async def stop_within(
    name: str, stop: Callable[[], Awaitable[None]], timeout_s: float = SHUTDOWN_STEP_S
) -> None:
    """Stop one subsystem. A hung or failing one is logged and skipped so the rest still stop
    (and ``santro.db`` is still closed cleanly)."""
    try:
        async with asyncio.timeout(timeout_s):
            await stop()
    except TimeoutError:
        log.error("core.stop_timeout", subsystem=name, timeout_s=timeout_s)
    except Exception as exc:
        log.error("core.stop_failed", subsystem=name, error=repr(exc)[:300])


def _select_servers(explicit: list[ServerSpec] | None, wanted: str | None) -> list[ServerSpec]:
    if explicit is not None:
        return explicit
    servers = discover_servers()
    if wanted is None:
        return servers
    names = {n.strip() for n in wanted.split(",") if n.strip()}
    return [s for s in servers if s.name in names]


def create_app(options: CoreOptions | None = None) -> FastAPI:
    opts = options or CoreOptions()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        async with AsyncExitStack() as stack:
            env = CoreEnv()
            paths = get_paths(opts.home or env.home).ensure()
            if opts.configure_logs:
                configure_logging(paths.logs, level=env.log_level, console=env.log_console)
            token = ensure_token(paths.auth_token)
            settings_store = SettingsStore(paths)
            settings_store.load()
            try:
                await asyncio.to_thread(backup_database, paths.db, paths.backups)
            except (OSError, sqlite3.Error) as exc:  # never block startup on a backup
                log.warning("db.backup_failed", error=repr(exc)[:300])
            db = await open_database(paths.db)
            stack.push_async_callback(db.close)
            bus = EventBus()
            traces = TraceRecorder(db)
            sessions = SessionManager(db, bus)
            actions = ActionLog(db, bus)
            approvals = ApprovalService(db, bus, ttl_s=opts.approval_ttl_s)
            facts = FactStore(db, bus)
            catalog = ToolCatalog(db)
            modes = ModeManager(ModeRegistry(paths.modes, paths.voice_models), settings_store, bus)
            follow_modes = asyncio.create_task(modes.follow(), name="modes")
            stack.callback(follow_modes.cancel)
            voice = VoiceBridge(
                bus,
                paths=paths,
                settings=lambda: settings_store.settings,
                command=opts.voice_command,
                modes=modes,
            )

            llm: LLMClient | None = None
            memory: MemoryManager | None = None
            gateway: ToolGateway | None = None
            registry: ToolRegistry | None = None
            brain: Brain
            if opts.brain is not None:
                brain = opts.brain
            else:
                fake = opts.fake_llm
                if fake is None and env.llm_provider == "fake" and env.fake_script is not None:
                    fake = ScriptedFakeLLM(FakeScript.load(env.fake_script))
                llm = LLMClient(
                    settings=lambda: settings_store.settings,
                    traces=traces,
                    provider="fake" if fake is not None else env.llm_provider,
                    ollama_url=env.ollama_url,
                    fake=fake,
                )
                llm.start_warm_up()
                base_embedder: Embedder = opts.embedder or (
                    HashingEmbedder()
                    if llm.provider == "fake"
                    else OllamaEmbedder(
                        lambda: settings_store.settings.models.embed, env.ollama_url
                    )
                )
                memory = MemoryManager(
                    db=db,
                    bus=bus,
                    facts=facts,
                    sessions=sessions,
                    actions=actions,
                    llm=llm,
                    embedder=CachedEmbedder(base_embedder),
                    lancedb_path=paths.lancedb,
                    settings=lambda: settings_store.settings,
                )
                await memory.start(ingest=opts.ingest)
                stack.push_async_callback(stop_within, "memory", memory.stop)
                local = opts.tools or LocalTools()
                for spec in local.specs():
                    await catalog.register(spec.to_contract())
                registry = ToolRegistry(
                    catalog,
                    _select_servers(opts.tool_servers, env.tool_servers),
                    env={"SANTRO_HOME": str(paths.home)},
                )
                await registry.start()
                stack.push_async_callback(stop_within, "tools", registry.stop)
                gateway = ToolGateway([registry, local], catalog)
                brain = SantroBrain(
                    llm=llm,
                    tools=gateway,
                    catalog=catalog,
                    sessions=sessions,
                    facts=facts,
                    voice=voice,
                    checkpointer=await _open_checkpointer(stack, paths),
                    memory=memory,
                    voices=VoiceSwitcher(settings_store, bus, paths, modes),
                    modes=modes,
                )
            runs = RunManager(
                db=db,
                bus=bus,
                sessions=sessions,
                actions=actions,
                approvals=approvals,
                settings=lambda: settings_store.settings,
                brain=brain,
            )
            if llm is not None:
                runs.on_finished(Titler(sessions, llm))
            if memory is not None:
                runs.on_finished(memory.on_run_finished)
            notifications = NotificationStore(db, bus)
            presence = Presence()
            proactive = ProactiveEngine(
                paths=paths,
                db=db,
                bus=bus,
                settings=lambda: settings_store.settings,
                router=NotificationRouter(
                    notifications, voice, lambda: settings_store.settings, presence
                ),
                runs=runs,
                sessions=sessions,
                gateway=gateway,
                modes=modes,
            )
            services = Services(
                paths=paths,
                token=token,
                settings_store=settings_store,
                db=db,
                bus=bus,
                traces=traces,
                sessions=sessions,
                actions=actions,
                approvals=approvals,
                runs=runs,
                facts=facts,
                notifications=notifications,
                tools=catalog,
                voice=voice,
                proactive=proactive,
                presence=presence,
                brain_ready=not isinstance(brain, UnavailableBrain),
                modes=modes,
                llm=llm,
                memory=memory,
                gateway=gateway,
                registry=registry,
            )

            async def tell(problem: str) -> None:
                hour = utcnow().strftime("%Y%m%d%H")  # the same problem once an hour at most
                await proactive.router.deliver(
                    NotificationDraft(
                        kind="system",
                        title="Voice",
                        body=problem,
                        dedupe_key=f"voice:{hour}:{problem}"[:300],
                    )
                )

            voice.attach(runs=runs, sessions=sessions, approvals=approvals, tell=tell)
            await voice.startup(autostart=env.voice_autostart)
            stack.push_async_callback(stop_within, "voice", voice.shutdown)
            await runs.recover()
            await proactive.start(schedule=env.proactive)
            stack.push_async_callback(stop_within, "proactive", proactive.stop)
            await approvals.expire_all()  # approvals can't survive a restart: their runs are gone
            stack.push_async_callback(stop_within, "runs", runs.shutdown)
            app.state.services = services
            app.state.ws_idle_timeout_s = opts.ws_idle_timeout_s
            log.info(
                "core.started",
                version=__version__,
                contract=CONTRACT_VERSION,
                home=str(paths.home),
                profile=services.settings.profile,
                llm_provider=llm.provider if llm else "custom",
            )
            yield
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
