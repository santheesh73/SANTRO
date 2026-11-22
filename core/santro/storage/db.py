"""SQLite engine (WAL mode), async sessions and programmatic Alembic migrations."""

from __future__ import annotations

import asyncio
import sqlite3
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import structlog
from alembic import command
from alembic.config import Config
from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from sqlmodel.ext.asyncio.session import AsyncSession

MIGRATIONS_DIR = Path(__file__).resolve().parent / "migrations"

log = structlog.get_logger(__name__)


def sqlite_url(db_path: Path, *, driver: str = "aiosqlite") -> str:
    """SQLAlchemy URL for ``db_path`` (``aiosqlite`` for runtime, ``pysqlite`` for Alembic)."""
    return f"sqlite+{driver}:///{db_path.resolve().as_posix()}"


def _apply_pragmas(dbapi_connection: Any, _record: Any) -> None:
    cursor = dbapi_connection.cursor()
    try:
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA synchronous=NORMAL")
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.execute("PRAGMA busy_timeout=5000")
    finally:
        cursor.close()


FTS_PREFIX = "episodes_fts"
"""FTS5 virtual table (and its shadow tables): created by raw SQL, invisible to autogenerate."""


def include_object(
    obj: Any, name: str | None, type_: str, reflected: bool, compare_to: Any
) -> bool:
    """Alembic filter: ignore the FTS5 tables, which SQLAlchemy can't model."""
    return not (type_ == "table" and name is not None and name.startswith(FTS_PREFIX))


def alembic_config(db_path: Path) -> Config:
    """An Alembic config that works both from source and from a frozen (PyInstaller) build."""
    cfg = Config()
    cfg.set_main_option("script_location", str(MIGRATIONS_DIR))
    cfg.set_main_option("sqlalchemy.url", sqlite_url(db_path, driver="pysqlite"))
    return cfg


def run_migrations(db_path: Path) -> None:
    """Upgrade ``db_path`` to the latest schema (blocking; call via :func:`asyncio.to_thread`)."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    command.upgrade(alembic_config(db_path), "head")
    # WAL is persistent per database file; set it once here so every later connection uses it.
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("PRAGMA journal_mode=WAL")
    finally:
        conn.close()


class Database:
    """Async engine + session factory for ``santro.db``."""

    def __init__(self, db_path: Path) -> None:
        self.path = db_path
        self.engine: AsyncEngine = create_async_engine(sqlite_url(db_path))
        event.listen(self.engine.sync_engine, "connect", _apply_pragmas)

    @asynccontextmanager
    async def session(self) -> AsyncIterator[AsyncSession]:
        """A unit of work; commits on success, rolls back on error."""
        async with AsyncSession(self.engine, expire_on_commit=False) as session:
            try:
                yield session
                await session.commit()
            except BaseException:
                await session.rollback()
                raise

    async def close(self) -> None:
        await self.engine.dispose()


async def open_database(db_path: Path) -> Database:
    """Migrate (in a worker thread) and return a ready :class:`Database`."""
    await asyncio.to_thread(run_migrations, db_path)
    log.info("db.ready", path=str(db_path))
    return Database(db_path)
