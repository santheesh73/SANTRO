"""Working memory: the last N turns verbatim plus a rolling summary of everything older.

The summary is refreshed in the background after a run once enough turns have scrolled out of
the verbatim window, so building a prompt never waits on an LLM.
"""

from __future__ import annotations

from dataclasses import dataclass

import structlog

from santro.api.errors import SantroError
from santro.api.schemas import Message
from santro.brain.llm import LLMClient
from santro.memory.redaction import redact_secrets
from santro.sessions.manager import SessionManager
from santro.storage.kv import KeyValueStore

log = structlog.get_logger(__name__)

VERBATIM_TURNS = 12
SUMMARY_TRIGGER = 6
"""Re-summarise once this many unsummarised messages have scrolled out of the window."""
MAX_SUMMARY_CHARS = 1500
SUMMARY_TIMEOUT_S = 60.0

SUMMARY_PROMPT = (
    "Update the running summary of this conversation between the user and their assistant "
    "Santro. Keep names, decisions, open questions and facts the user stated; drop small talk. "
    "At most 120 words, plain prose. Reply with the summary only."
)


@dataclass(frozen=True, slots=True)
class WorkingContext:
    history: list[Message]
    summary: str | None


class WorkingMemory:
    def __init__(self, sessions: SessionManager, kv: KeyValueStore, llm: LLMClient | None) -> None:
        self._sessions = sessions
        self._kv = kv
        self._llm = llm

    async def context(self, session_id: str, *, exclude_message_id: str) -> WorkingContext:
        recent = await self._sessions.recent_messages(session_id, VERBATIM_TURNS + 1)
        history = [m for m in recent if m.id != exclude_message_id][-VERBATIM_TURNS:]
        stored = await self._kv.get(session_id)
        summary = stored.get("text") if isinstance(stored, dict) else None
        return WorkingContext(history=history, summary=summary or None)

    async def maybe_summarize(self, session_id: str) -> bool:
        """Fold messages older than the verbatim window into the summary. Returns True if it
        produced a new summary."""
        if self._llm is None:
            return False
        session = await self._sessions.get(session_id)
        if session.message_count <= VERBATIM_TURNS + SUMMARY_TRIGGER:
            return False
        stored = await self._kv.get(session_id) or {}
        covered = int(stored.get("covered", 0)) if isinstance(stored, dict) else 0
        older_count = session.message_count - VERBATIM_TURNS
        if older_count - covered < SUMMARY_TRIGGER:
            return False
        page = await self._sessions.list_messages(session_id, limit=older_count, offset=0)
        new_messages = [
            m for m in page.items[covered:older_count] if m.role in ("user", "assistant")
        ]
        transcript = "\n".join(f"{m.role}: {redact_secrets(m.content)[:600]}" for m in new_messages)
        previous = stored.get("text", "") if isinstance(stored, dict) else ""
        try:
            completion = await self._llm.complete(
                [
                    {"role": "system", "content": SUMMARY_PROMPT},
                    {
                        "role": "user",
                        "content": f"Summary so far: {previous or '(none)'}\n\nNew turns:\n"
                        f"{transcript}",
                    },
                ],
                role="main",
                timeout_s=SUMMARY_TIMEOUT_S,
                temperature=0.2,
                max_tokens=300,
            )
        except SantroError as exc:
            log.info("working.summary_failed", reason=exc.code)
            return False
        text = " ".join(completion.content.split())[:MAX_SUMMARY_CHARS]
        if not text:
            return False
        await self._kv.set(session_id, {"text": text, "covered": older_count})
        return True

    async def forget(self, session_id: str) -> None:
        await self._kv.delete(session_id)
