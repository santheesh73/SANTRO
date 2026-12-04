"""Store-level behaviour not reachable through the REST surface yet."""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest

from santro.api.errors import SantroError
from santro.bus import EventBus
from santro.config.paths import SantroPaths
from santro.memory.facts import FactStore
from santro.proactive.notifications import NotificationStore
from santro.sessions.manager import SessionManager
from santro.storage import Database, open_database
from santro.voice_bridge.client import VoiceBridge


@pytest.fixture
async def db(paths: SantroPaths) -> AsyncIterator[Database]:
    database = await open_database(paths.db)
    yield database
    await database.close()


async def test_fact_key_conflicts_and_updates(db: Database) -> None:
    bus = EventBus()
    sub = bus.subscribe()
    facts = FactStore(db, bus)
    editor = await facts.create(kind="profile", key="editor", content="VS Code")
    music = await facts.create(kind="profile", key="music", content="Spotify")
    with pytest.raises(SantroError) as excinfo:
        await facts.create(kind="profile", key="editor", content="Vim")
    assert excinfo.value.code == "conflict"
    with pytest.raises(SantroError) as excinfo:
        await facts.update(music.id, key="editor")
    assert excinfo.value.code == "conflict"
    renamed = await facts.update(music.id, key="player")
    assert renamed.key == "player" and renamed.content == "Spotify"
    cleared = await facts.update(music.id, key=None)
    assert cleared.key is None
    assert [f.key for f in await facts.profile_facts()] == [None, "editor"]
    assert (await facts.get(editor.id)).content == "VS Code"
    ops = []
    while sub.pending():
        ops.append((await sub.get()).data.op)  # type: ignore[attr-defined]
    assert ops == ["created", "created", "updated", "updated"]
    with pytest.raises(SantroError):
        await facts.get("fct_missing")


async def test_notifications_dedupe_and_filters(db: Database) -> None:
    bus = EventBus()
    sub = bus.subscribe()
    store = NotificationStore(db, bus)
    first = await store.create(
        kind="ci",
        title="CI failed",
        body="tests",
        priority="high",
        dedupe_key="ci:run:1",
        delivered_via=["app", "voice"],
    )
    assert first is not None and first.delivered_via == ["app", "voice"]
    assert await store.create(kind="ci", title="again", body="x", dedupe_key="ci:run:1") is None
    await store.create(kind="system", title="hello", body="x")
    assert sub.pending() == 2
    await store.mark_read(first.id)
    unread = await store.list(limit=10, offset=0, unread=True)
    read = await store.list(limit=10, offset=0, unread=False)
    assert [n.title for n in unread.items] == ["hello"]
    assert [n.id for n in read.items] == [first.id]
    page = await store.list(limit=1, offset=0)
    assert len(page.items) == 1 and page.next_cursor
    with pytest.raises(SantroError):
        await store.mark_read("ntf_missing")


async def test_session_helpers(db: Database) -> None:
    sessions = SessionManager(db, EventBus())
    briefs = await sessions.find_or_create("Briefs", "system")
    assert (await sessions.find_or_create("Briefs", "system")).id == briefs.id
    assert await sessions.exists(briefs.id) and not await sessions.exists("ses_missing")
    for i in range(5):
        await sessions.add_message(briefs.id, role="user", content=f"m{i}")
    recent = await sessions.recent_messages(briefs.id, 3)
    assert [m.content for m in recent] == ["m2", "m3", "m4"]
    assert await sessions.count() == 1
    with pytest.raises(SantroError):
        await sessions.add_message("ses_missing", role="user", content="x")
    with pytest.raises(SantroError):
        await sessions.update("ses_missing", title="x")


async def test_voice_bridge_unavailable_semantics() -> None:
    bus = EventBus()
    voice = VoiceBridge(bus)
    assert voice.status.available is False and voice.status.state == "disabled"
    for command in (voice.start, voice.mute, voice.unmute, voice.ptt_start):
        with pytest.raises(SantroError) as excinfo:
            await command()
        assert excinfo.value.code == "unavailable"
    assert (await voice.stop()).running is False
    assert (await voice.ptt_stop()).state == "disabled"
    assert await voice.stop_activity() is False


async def test_concurrent_finish_emits_once(db: Database) -> None:
    """The kill switch and a run's cleanup may finish the same action at once (Windows CI)."""
    import asyncio

    from santro.tools.actions import ActionLog

    bus = EventBus()
    sub = bus.subscribe()
    actions = ActionLog(db, bus)
    action = await actions.start(tool="notes.list", args={}, tier="read", run_id="run_x")
    assert (await sub.get()).type == "tool.started"
    results = await asyncio.gather(
        actions.cancel_running(reason="kill"),
        actions.cancel_running(run_id=None, reason="settle"),
        actions.finish(action.id, "succeeded"),
    )
    finished = []
    while sub._queue:  # drain what was published
        finished.append(await sub.get())
    assert [e.type for e in finished] == ["tool.finished"]
    assert results[0] + results[1] >= 1
    assert (await actions.get(action.id)).status in {"cancelled", "succeeded"}
