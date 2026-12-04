"""Startup backups of ``santro.db`` into ``SANTRO_HOME/backups`` (the newest few are kept).

SQLite's online backup API copies a consistent snapshot even with a WAL file next to it, so this
is safe while another connection is open. Backups run before migrations, so a migration that goes
wrong can be undone by copying the newest backup over ``santro.db``.
"""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime
from pathlib import Path

import structlog

log = structlog.get_logger(__name__)

KEEP_BACKUPS = 5
PREFIX = "santro-"


def backup_database(
    db_path: Path, backups: Path, *, keep: int = KEEP_BACKUPS, now: datetime | None = None
) -> Path | None:
    """Copy ``db_path`` to ``backups/santro-<UTC time>.db``; prune to the newest ``keep``.

    Returns the new backup, or ``None`` when there is no database yet. Blocking: call it with
    :func:`asyncio.to_thread`.
    """
    if not db_path.is_file():
        return None
    backups.mkdir(parents=True, exist_ok=True)
    stamp = (now or datetime.now(UTC)).strftime("%Y%m%dT%H%M%SZ")
    target = backups / f"{PREFIX}{stamp}.db"
    counter = 1
    while target.exists():
        target = backups / f"{PREFIX}{stamp}-{counter}.db"
        counter += 1
    partial = target.with_suffix(".partial")
    source = sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True)
    try:
        destination = sqlite3.connect(partial)
        try:
            source.backup(destination)
        finally:
            destination.close()
    finally:
        source.close()
    partial.replace(target)
    for old in existing_backups(backups)[:-keep] if keep > 0 else []:
        old.unlink(missing_ok=True)
    log.info("db.backed_up", path=str(target))
    return target


def existing_backups(backups: Path) -> list[Path]:
    """Backups oldest first (names sort by time)."""
    if not backups.is_dir():
        return []
    return sorted(backups.glob(f"{PREFIX}*.db"))
