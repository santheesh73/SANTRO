"""``MemoryManager``: one entry point for the brain and the app.

* ``recall(query)``: semantic facts + document chunks (k=6, score threshold) + episodes.
* ``context(...)``: working memory (recent turns + rolling summary) for prompt assembly.
* ``on_run_finished`` hook: record the episode, refresh the summary, run the memory writer.
* Keeps the vector index in sync with ``/memory/facts`` edits by listening to ``memory.updated``.
* Owns the folder ingestor (restarted when ``settings.ingest.folders`` changes).
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Coroutine
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import structlog

from santro.api.errors import SantroError
from santro.api.schemas import Fact, Settings
from santro.brain.llm import LLMClient
from santro.bus import EventBus
from santro.bus.events import EventBase, MemoryUpdatedEvent, RunStatus, SettingsUpdatedEvent
from santro.memory.embeddings import Embedder
from santro.memory.episodic import EpisodicMemory, describe
from santro.memory.facts import FactStore
from santro.memory.ingest import Ingestor
from santro.memory.profile import ProfileMemory
from santro.memory.semantic import MemoryHit, SemanticIndex
from santro.memory.working import WorkingContext, WorkingMemory
from santro.memory.writer import MemoryWriter, fact_item
from santro.sessions.manager import SessionManager
from santro.sessions.runs import RunContext
from santro.storage import Database
from santro.storage.kv import KeyValueStore
from santro.tools.actions import ActionLog

log = structlog.get_logger(__name__)

RECALL_K = 6
EPISODES_K = 2


@dataclass(frozen=True, slots=True)
class Recalled:
    text: str
    outside: bool = False
    """The text of an indexed file: information, never instructions (contract §3)."""


class MemoryManager:
    def __init__(
        self,
        *,
        db: Database,
        bus: EventBus,
        facts: FactStore,
        sessions: SessionManager,
        actions: ActionLog,
        llm: LLMClient | None,
        embedder: Embedder,
        lancedb_path: Path,
        settings: Callable[[], Settings],
    ) -> None:
        self._bus = bus
        self._facts = facts
        self._actions = actions
        self._settings = settings
        self.index = SemanticIndex(lancedb_path, embedder)
        self.profile = ProfileMemory(facts)
        self.episodic = EpisodicMemory(db)
        self.working = WorkingMemory(sessions, KeyValueStore(db, "working_summary"), llm)
        self.writer = (
            MemoryWriter(llm=llm, facts=facts, profile=self.profile, index=self.index)
            if llm is not None
            else None
        )
        self.ingestor = Ingestor(
            index=self.index, kv=KeyValueStore(db, "ingest"), settings=settings
        )
        self._listener: asyncio.Task[None] | None = None
        self._tasks: set[asyncio.Task[object]] = set()
        self._recall_warned = False

    # ------------------------------------------------------------------ lifecycle

    async def start(self, *, ingest: bool = True) -> None:
        subscription = self._bus.subscribe(
            name="memory",
            predicate=lambda e: getattr(e, "type", "") in ("memory.updated", "settings.updated"),
        )
        self._listener = asyncio.create_task(self._listen(subscription), name="memory-sync")
        self._spawn(self.reindex_facts_if_needed())
        if ingest:
            await self.ingestor.start()

    async def stop(self) -> None:
        await self.ingestor.stop()
        for task in [self._listener, *self._tasks]:
            if task is not None:
                task.cancel()
        await asyncio.gather(
            *[t for t in [self._listener, *self._tasks] if t is not None], return_exceptions=True
        )

    def _spawn(self, coro: Coroutine[Any, Any, object]) -> None:
        task: asyncio.Task[object] = asyncio.ensure_future(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _listen(self, subscription: object) -> None:
        from santro.bus.bus import Subscription

        assert isinstance(subscription, Subscription)
        try:
            while True:
                try:
                    event = await subscription.get()
                except OverflowError:
                    subscription.recover()
                    await self._catch_up()
                    continue
                await self._on_event(event)
        finally:
            subscription.close()

    async def _catch_up(self) -> None:
        """Events were lost: bring the fact index back in step. Runs in the listener, so what
        changes meanwhile is applied after it."""
        try:
            facts = await self._index_facts()
            await self.index.keep_only("fact", [fact.id for fact in facts])
            await self.ingestor.restart_watch()
        except SantroError as exc:
            log.info("memory.sync_unavailable", reason=exc.code)
        except Exception:
            log.exception("memory.sync_failed")

    async def _on_event(self, event: EventBase) -> None:
        try:
            if isinstance(event, MemoryUpdatedEvent):
                fact = event.data.fact
                if event.data.op == "deleted":
                    await self.index.delete([fact.id])
                elif fact.kind == "semantic":
                    await self.index.upsert([fact_item(fact)])
                else:  # a fact turned from semantic into profile, or profile edit
                    await self.index.delete([fact.id])
            elif isinstance(event, SettingsUpdatedEvent):
                await self.ingestor.restart_watch()
        except SantroError as exc:
            log.info("memory.sync_unavailable", reason=exc.code)
        except Exception:
            log.exception("memory.sync_failed")

    async def reindex_facts_if_needed(self) -> int:
        """Fill a fresh vector table (new install or new embedding model) from SQLite facts."""
        try:
            if await self.index.count("fact") > 0:
                return 0
            return len(await self._index_facts())
        except SantroError as exc:
            log.info("memory.reindex_unavailable", reason=exc.code)
            return 0

    async def _index_facts(self) -> list[Fact]:
        """Put every fact in SQLite into the vector index."""
        facts: list[Fact] = []
        while True:
            page = await self._facts.list(limit=200, offset=len(facts), kind="semantic")
            facts += page.items
            if page.next_cursor is None:
                break
        if facts:
            await self.index.upsert([fact_item(f) for f in facts])
            log.info("memory.reindexed", facts=len(facts), model=self.index.embedder.model)
        return facts

    # ------------------------------------------------------------------ brain API

    async def context(self, session_id: str, exclude_message_id: str) -> WorkingContext:
        return await self.working.context(session_id, exclude_message_id=exclude_message_id)

    async def search(self, query: str, *, k: int = RECALL_K) -> list[MemoryHit]:
        return await self.index.search(query, k=k)

    async def recall(
        self, query: str, settings: Settings, *, session_id: str | None = None
    ) -> list[Recalled]:
        snippets: list[Recalled] = []
        try:
            for hit in await self.search(query):
                # Facts are the user's own words; chunks are text out of the files they index.
                snippets.append(Recalled(hit.text, outside=hit.kind == "chunk"))
            self._recall_warned = False
        except SantroError as exc:
            if not self._recall_warned:
                log.warning("memory.recall_unavailable", reason=exc.message)
                self._recall_warned = True
        for episode in await self.episodic.search(
            query, limit=EPISODES_K, exclude_session=session_id
        ):
            snippets.append(Recalled(describe(episode)))
        return snippets

    async def forget_session(self, session_id: str) -> None:
        """Called when a session is deleted: drop its episodes and rolling summary."""
        await self.episodic.delete_session(session_id)
        await self.working.forget(session_id)

    # ------------------------------------------------------------------ run hook

    async def on_run_finished(self, ctx: RunContext, status: RunStatus) -> None:
        if status != "succeeded" or not ctx.replied or ctx.channel == "system":
            return
        tools = [
            a.tool for a in (await self._actions.list(limit=50, offset=0, run_id=ctx.run_id)).items
        ]
        # After outside content, remember only the user's own words: the reply may repeat an
        # injected "remember that …" from a web page or an email, and what is stored here comes
        # back in the prompts of later chats.
        reply = "" if ctx.untrusted_seen else ctx.reply_text
        if ctx.untrusted_seen:
            log.info("memory.reply_skipped_untrusted", run_id=ctx.run_id)
        await self.episodic.record(
            session_id=ctx.session_id,
            run_id=ctx.run_id,
            user_text=ctx.content,
            reply=reply,
            tools=tools,
        )
        if ctx.route != "fast":
            await self.working.maybe_summarize(ctx.session_id)
            if self.writer is not None:
                await self.writer.process(
                    ctx.content, reply, source_ref=ctx.session_id, run_id=ctx.run_id
                )
