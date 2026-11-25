"""P10 hardening: startup DB backups, bounded shutdown steps, voice log rotation."""

from __future__ import annotations

import asyncio
import logging
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import structlog

from santro.app import CoreOptions, create_app, stop_within
from santro.storage.backup import backup_database, existing_backups


def make_db(path: Path, rows: int = 3) -> None:
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("CREATE TABLE t (n INTEGER)")
    conn.executemany("INSERT INTO t VALUES (?)", [(i,) for i in range(rows)])
    conn.commit()
    conn.close()


def count_rows(path: Path) -> int:
    conn = sqlite3.connect(path)
    try:
        return int(conn.execute("SELECT count(*) FROM t").fetchone()[0])
    finally:
        conn.close()


def test_backup_copies_a_consistent_snapshot(tmp_path: Path) -> None:
    backups = tmp_path / "backups"
    assert backup_database(tmp_path / "missing.db", backups) is None
    db = tmp_path / "santro.db"
    make_db(db, rows=7)
    live = sqlite3.connect(db)  # a writer holding the WAL open doesn't matter
    try:
        target = backup_database(db, backups)
    finally:
        live.close()
    assert target is not None and target.parent == backups
    assert target.name.startswith("santro-") and target.suffix == ".db"
    assert count_rows(target) == 7
    assert not list(backups.glob("*.partial"))


def test_backups_keep_the_newest_five(tmp_path: Path) -> None:
    db = tmp_path / "santro.db"
    make_db(db)
    backups = tmp_path / "backups"
    start = datetime(2026, 11, 24, 8, 0, tzinfo=UTC)
    made = [backup_database(db, backups, now=start + timedelta(minutes=i)) for i in range(7)]
    kept = existing_backups(backups)
    assert kept == made[2:], "the two oldest are pruned"
    again = backup_database(db, backups, now=start + timedelta(minutes=6))
    assert again is not None and again.name.endswith("-1.db"), "same second: no overwrite"
    assert len(existing_backups(backups)) == 5


async def test_core_backs_up_on_every_start(tmp_path: Path) -> None:
    for _ in range(2):
        app = create_app(CoreOptions(home=tmp_path, ingest=False, configure_logs=False))
        async with app.router.lifespan_context(app):
            pass
    backups = existing_backups(tmp_path / "backups")
    assert len(backups) == 1, "the first start had no database to back up"
    conn = sqlite3.connect(backups[0])
    try:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    finally:
        conn.close()
    assert {"sessions", "messages", "runs"} <= tables


class RecordingLog:
    def __init__(self) -> None:
        self.events: list[tuple[str, str]] = []

    def error(self, event: str, **fields: object) -> None:
        self.events.append((event, str(fields["subsystem"])))


async def test_stop_within_bounds_and_isolates_each_step(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import santro.app

    recorded = RecordingLog()  # structlog may have cached its loggers already: stub the module's
    monkeypatch.setattr(santro.app, "log", recorded)
    order: list[str] = []

    async def hangs() -> None:
        order.append("hang")
        await asyncio.sleep(60)

    async def breaks() -> None:
        order.append("break")
        raise RuntimeError("boom")

    async def fine() -> None:
        order.append("fine")

    await stop_within("voice", hangs, timeout_s=0.05)
    await stop_within("tools", breaks)
    await stop_within("runs", fine)
    assert order == ["hang", "break", "fine"]
    assert recorded.events == [("core.stop_timeout", "voice"), ("core.stop_failed", "tools")]


def test_voice_log_rotates(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import voice.__main__ as voice_main

    monkeypatch.setattr(voice_main, "LOG_MAX_BYTES", 400)
    log_file = tmp_path / "voice.jsonl"
    try:
        voice_main._configure_logging(log_file)
        log = structlog.get_logger("voice.test")
        for i in range(40):
            log.info("voice.turn", n=i, padding="x" * 20)
        rotated = sorted(p.name for p in tmp_path.iterdir())
        assert rotated[:2] == ["voice.jsonl", "voice.jsonl.1"]
        assert len(rotated) <= 1 + voice_main.LOG_BACKUPS
        assert log_file.read_text(encoding="utf-8").startswith('{"')
    finally:
        for handler in logging.getLogger("voice").handlers:
            handler.close()
        logging.getLogger("voice").handlers.clear()
        structlog.reset_defaults()


def test_utf8_stdio_survives_legacy_code_pages(monkeypatch: pytest.MonkeyPatch) -> None:
    """Windows pipes default to cp1252, which can't print ✓ (seen in CI on the smoke test)."""
    import io
    import sys

    from santro.observability.console import utf8_stdio

    raw = io.BytesIO()
    legacy = io.TextIOWrapper(raw, encoding="cp1252", newline="\n")  # same bytes on every OS
    monkeypatch.setattr(sys, "stdout", legacy)
    monkeypatch.setattr(sys, "stderr", io.TextIOWrapper(io.BytesIO(), encoding="utf-8"))
    utf8_stdio()
    sys.stdout.write("✓ ok → ✗\n")
    legacy.flush()
    assert raw.getvalue().decode("utf-8") == "✓ ok → ✗\n"
