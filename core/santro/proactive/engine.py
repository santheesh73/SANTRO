"""The proactive engine: discovers watchers and brief sections, schedules them (APScheduler,
SQLite job store), runs them, and routes what they find through :mod:`santro.proactive.notify`.

Job ids: ``watcher:<name>`` (every ``interval_s``), ``brief:<morning|evening>`` (at
``[briefs] <kind>_time`` in ``[user] timezone``) and ``modes:auto`` (every minute while
``[modes.auto_switch]`` is enabled). Settings changes reschedule immediately.
"""

from __future__ import annotations

import asyncio
import contextlib
import importlib
import json
import pkgutil
from collections.abc import Callable
from typing import Any

import httpx
import structlog

from santro.api.errors import SantroError
from santro.api.schemas import Notification, Settings
from santro.bus import EventBus
from santro.config.paths import SantroPaths
from santro.modes import ModeManager
from santro.proactive import mode_rules
from santro.proactive import watchers as watchers_package
from santro.proactive.briefs.runner import BriefBrain, BriefRunner
from santro.proactive.notify import NotificationRouter, local_now
from santro.proactive.scheduler import JobSpec, ProactiveScheduler
from santro.proactive.sdk import BriefContext, BriefKind, Watcher, WatcherContext
from santro.sessions.manager import SessionManager
from santro.sessions.runs import RunManager
from santro.storage import Database
from santro.storage.kv import KeyValueStore
from santro.tools.gateway import ToolGateway

log = structlog.get_logger(__name__)

WATCHER_TIMEOUT_S = 60.0
BRIEFS_SESSION = "Briefs"


def discover_watchers() -> dict[str, Watcher]:
    """One instance of each ``Watcher`` subclass defined in ``santro/proactive/watchers/*``."""
    found: dict[str, Watcher] = {}
    for module_info in pkgutil.iter_modules(watchers_package.__path__):
        if module_info.name.startswith("_"):
            continue
        try:
            module = importlib.import_module(f"{watchers_package.__name__}.{module_info.name}")
        except Exception as exc:  # a broken plug-in must not stop the core
            log.error("watcher.import_failed", module=module_info.name, error=repr(exc)[:300])
            continue
        for value in vars(module).values():
            if (
                isinstance(value, type)
                and issubclass(value, Watcher)
                and value is not Watcher
                and value.__module__ == module.__name__
            ):
                watcher = value()
                found[watcher.name] = watcher
    return found


def _watcher_settings(settings: Settings, name: str) -> Any:
    return getattr(settings.watchers, name, None)


class ProactiveEngine:
    def __init__(
        self,
        *,
        paths: SantroPaths,
        db: Database,
        bus: EventBus,
        settings: Callable[[], Settings],
        router: NotificationRouter,
        runs: RunManager,
        sessions: SessionManager,
        gateway: ToolGateway | None,
        watchers: dict[str, Watcher] | None = None,
        modes: ModeManager | None = None,
    ) -> None:
        self._paths = paths
        self._db = db
        self._bus = bus
        self._settings = settings
        self.router = router
        self._runs = runs
        self._sessions = sessions
        self._gateway = gateway
        self.watchers = discover_watchers() if watchers is None else watchers
        self.briefs = BriefRunner(settings, self._brief_context, router)
        self._http = httpx.AsyncClient(timeout=30, follow_redirects=True)
        self.mode_rules = mode_rules.ModeScheduler(modes, router) if modes is not None else None
        self.scheduler: ProactiveScheduler | None = None
        self._follow: asyncio.Task[None] | None = None

    # ----------------------------------------------------------------- lifecycle

    async def start(self, *, schedule: bool = True) -> None:
        if schedule:
            self.scheduler = ProactiveScheduler(self._paths.home / "scheduler.db", self.fire)
            self.scheduler.start()
            self.resync()
            self._follow = asyncio.create_task(self._follow_settings(), name="proactive:settings")
        log.info("proactive.started", watchers=sorted(self.watchers), scheduled=schedule)

    async def stop(self) -> None:
        if self._follow is not None:
            self._follow.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._follow
        if self.scheduler is not None:
            self.scheduler.shutdown()
        await self._http.aclose()

    def desired_jobs(self, settings: Settings) -> dict[str, JobSpec]:
        jobs: dict[str, JobSpec] = {}
        for name, watcher in self.watchers.items():
            config = _watcher_settings(settings, name)
            if config is None or not config.enabled:
                continue
            seconds = int(getattr(config, "interval_s", watcher.default_interval_s))
            jobs[f"watcher:{name}"] = JobSpec(kind="interval", seconds=seconds)
        tz = settings.user.timezone
        for kind in ("morning", "evening"):
            if getattr(settings.briefs, f"{kind}_enabled"):
                hour, minute = (int(p) for p in getattr(settings.briefs, f"{kind}_time").split(":"))
                jobs[f"brief:{kind}"] = JobSpec(kind="cron", hour=hour, minute=minute, timezone=tz)
        if self.mode_rules is not None and settings.modes.auto_switch.enabled:
            jobs[mode_rules.JOB_ID] = JobSpec(kind="interval", seconds=mode_rules.INTERVAL_S)
        return jobs

    def resync(self) -> None:
        if self.scheduler is not None:
            self.scheduler.sync(self.desired_jobs(self._settings()))

    async def _follow_settings(self) -> None:
        subscription = self._bus.subscribe(
            predicate=lambda e: getattr(e, "type", "") == "settings.updated",
            name="proactive",
        )
        try:
            while True:
                try:
                    await subscription.get()
                except OverflowError:  # resync reads the current settings anyway
                    subscription.recover()
                self.resync()
        finally:
            self._bus.unsubscribe(subscription)

    async def fire(self, job_id: str) -> None:
        """Scheduler entry point."""
        kind, _, name = job_id.partition(":")
        try:
            if kind == "watcher":
                await self.run_watcher(name)
            elif kind == "brief" and name in ("morning", "evening"):
                await self.run_brief(name)  # type: ignore[arg-type]
            elif job_id == mode_rules.JOB_ID and self.mode_rules is not None:
                await self.mode_rules.tick()
        except Exception as exc:
            log.error("proactive.job_failed", job=job_id, error=repr(exc)[:300])

    # ----------------------------------------------------------------- watchers

    def _context(self, plugin: str) -> WatcherContext:
        return WatcherContext(
            settings=self._settings(),
            http=self._http,
            log=structlog.get_logger(f"santro.proactive.{plugin}"),
            state=KeyValueStore(self._db, f"plugin:{plugin}"),
            _call_tool=self._call_tool,
        )

    def _brief_context(self, section: str, kind: BriefKind) -> BriefContext:
        base = self._context(f"brief.{section}")
        return BriefContext(
            settings=base.settings,
            http=base.http,
            log=base.log,
            state=base.state,
            _call_tool=self._call_tool,
            now=local_now(base.settings),
            kind=kind,
        )

    async def _call_tool(self, name: str, **args: Any) -> Any:
        """Read-tier tools only; returns parsed JSON when the tool returned JSON."""
        if self._gateway is None:
            raise SantroError("unavailable", "Tools are not available in this core")
        spec = self._gateway.spec(name)
        if spec is None:
            raise SantroError("not_found", f"Tool {name} is not installed")
        if spec.tier != "read":
            raise PermissionError(f"{name} is a {spec.tier} tool; plug-ins may only use read tools")
        result = await self._gateway.invoke(name, args)
        try:
            return json.loads(result.content)
        except (TypeError, ValueError):
            return result.content

    async def run_watcher(self, name: str) -> list[Notification]:
        watcher = self.watchers.get(name)
        if watcher is None:
            raise SantroError("not_found", f"No watcher named {name}")
        try:
            drafts = await asyncio.wait_for(watcher.check(self._context(name)), WATCHER_TIMEOUT_S)
        except TimeoutError:
            log.warning("watcher.timeout", watcher=name)
            return []
        delivered: list[Notification] = []
        for draft in drafts:
            notification = await self.router.deliver(draft)
            if notification is not None:
                delivered.append(notification)
        log.info("watcher.checked", watcher=name, drafts=len(drafts), delivered=len(delivered))
        return delivered

    # ----------------------------------------------------------------- briefs

    async def run_brief(self, kind: BriefKind) -> str:
        """Start a brief run in the "Briefs" session; returns its run id."""
        session = await self._sessions.find_or_create(BRIEFS_SESSION, "system")
        _message, run_id = await self._runs.submit(
            session.id,
            f"Run the {kind} brief",
            role="system",
            channel="system",
            route="agent",
            brain=BriefBrain(self.briefs, kind),
        )
        return run_id
