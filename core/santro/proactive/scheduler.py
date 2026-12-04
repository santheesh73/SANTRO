"""APScheduler with a SQLite job store (``SANTRO_HOME/scheduler.db``).

Jobs are persisted, so a morning brief whose time passed while the PC slept still fires on wake
(within its misfire grace), and missed watcher runs coalesce into one. APScheduler stores a
job's callable by import path, so every job points at :func:`dispatch`, which hands the job id
to the engine registered for that job store.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import structlog

log = structlog.get_logger(__name__)

Handler = Callable[[str], Awaitable[None]]

# job store path → the engine's handler. A registry because APScheduler re-creates jobs from
# their stored import path; one entry per running core (tests run several, in one process).
_HANDLERS: dict[str, Handler] = {}

BRIEF_GRACE_S = 3 * 3600
WATCHER_GRACE_S = 120


async def dispatch(store_key: str, job_id: str) -> None:
    handler = _HANDLERS.get(store_key)
    if handler is None:
        log.warning("scheduler.no_handler", job_id=job_id)
        return
    await handler(job_id)


@dataclass(frozen=True, slots=True)
class JobSpec:
    """``cron`` (``hour``/``minute`` in ``timezone``) or ``interval`` (``seconds``)."""

    kind: str
    hour: int = 0
    minute: int = 0
    timezone: str = "UTC"
    seconds: int = 0

    def trigger(self) -> Any:
        from apscheduler.triggers.cron import CronTrigger
        from apscheduler.triggers.interval import IntervalTrigger

        if self.kind == "cron":
            return CronTrigger(hour=self.hour, minute=self.minute, timezone=self.timezone)
        return IntervalTrigger(seconds=self.seconds)

    @property
    def grace_s(self) -> int:
        return BRIEF_GRACE_S if self.kind == "cron" else WATCHER_GRACE_S


class ProactiveScheduler:
    def __init__(self, db_path: Path, handler: Handler) -> None:
        from apscheduler.jobstores.sqlalchemy import SQLAlchemyJobStore
        from apscheduler.schedulers.asyncio import AsyncIOScheduler

        self.key = str(db_path)
        self._handler = handler
        self.finished: dict[str, int] = {}
        """Completed runs per job id (success or error). With ``max_instances=1`` a run that is
        still going makes the scheduler skip the next one, so tests wait on this."""
        self._scheduler = AsyncIOScheduler(
            jobstores={"default": SQLAlchemyJobStore(url=f"sqlite:///{db_path}")},
            job_defaults={"coalesce": True, "max_instances": 1},
            timezone="UTC",
        )

    async def _run(self, job_id: str) -> None:
        try:
            await self._handler(job_id)
        finally:
            self.finished[job_id] = self.finished.get(job_id, 0) + 1

    def start(self) -> None:
        _HANDLERS[self.key] = self._run
        self._scheduler.start()

    def shutdown(self) -> None:
        if self._scheduler.running:
            self._scheduler.shutdown(wait=False)
        _HANDLERS.pop(self.key, None)

    def sync(self, desired: dict[str, JobSpec]) -> None:
        """Make the stored jobs match ``desired`` (job id → spec), keeping unchanged ones."""
        for job in self._scheduler.get_jobs():
            if job.id not in desired:
                job.remove()
        for job_id, spec in desired.items():
            existing = self._scheduler.get_job(job_id)
            if existing is not None and _same(existing.trigger, spec):
                continue  # keep its stored next run (a brief missed while asleep still fires)
            self._scheduler.add_job(
                dispatch,
                spec.trigger(),
                args=[self.key, job_id],
                id=job_id,
                name=job_id,
                replace_existing=True,
                misfire_grace_time=spec.grace_s,
            )
        log.info("scheduler.synced", jobs=sorted(desired))

    def next_run(self, job_id: str) -> Any:
        job = self._scheduler.get_job(job_id)
        return None if job is None else job.next_run_time

    def wakeup(self) -> None:
        """Re-check for due jobs now (APScheduler otherwise sleeps until the next one)."""
        self._scheduler.wakeup()


def _same(trigger: Any, spec: JobSpec) -> bool:
    new = spec.trigger()
    if str(trigger) != str(new):
        return False
    return spec.kind != "cron" or str(getattr(trigger, "timezone", "")) == spec.timezone
