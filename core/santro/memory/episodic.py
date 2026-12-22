"""Episodic memory: finished exchanges in SQLite, searchable with FTS5 (BM25).

Later chats read these rows back in their prompt, so secrets are removed before a row is written,
and an exchange that read outside content is stored without Santro's reply.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import text

from santro.api.schemas import new_id, utcnow
from santro.memory.redaction import redact_secrets
from santro.storage import Database
from santro.storage.models import EpisodeRow

MAX_STORED_CHARS = 2000
RECALL_WINDOW_DAYS = 90
_STOPWORD_TEXT = """
the a an and or but is are was were be been to of in on at for with my me i you it this that what
which who how when where why do does did can could would should will please about tell show give
make get have has had from your our we they them there
"""
STOPWORDS = frozenset(_STOPWORD_TEXT.split())


@dataclass(frozen=True, slots=True)
class Episode:
    id: str
    session_id: str
    created_at: datetime
    user_text: str
    reply: str


def fts_query(query: str, max_terms: int = 8) -> str | None:
    """Turn free text into a safe FTS5 ``OR`` query of quoted keywords."""
    words = [w for w in re.findall(r"[\w']+", query.lower()) if len(w) > 2 and w not in STOPWORDS]
    unique = list(dict.fromkeys(words))[:max_terms]
    if not unique:
        return None
    return " OR ".join('"' + w.replace('"', "") + '"' for w in unique)


class EpisodicMemory:
    def __init__(self, db: Database) -> None:
        self._db = db

    async def record(
        self, *, session_id: str, run_id: str, user_text: str, reply: str, tools: list[str]
    ) -> Episode:
        row = EpisodeRow(
            id=f"epi_{new_id('evt')[4:]}",
            session_id=session_id,
            run_id=run_id,
            user_text=redact_secrets(user_text)[:MAX_STORED_CHARS],
            reply=redact_secrets(reply)[:MAX_STORED_CHARS],
            tools=tools,
        )
        async with self._db.session() as s:
            s.add(row)
            await s.flush()
            await s.exec(  # type: ignore[call-overload]
                text(
                    "INSERT INTO episodes_fts (episode_id, session_id, text) "
                    "VALUES (:id, :session, :text)"
                ),
                params={
                    "id": row.id,
                    "session": session_id,
                    "text": f"{row.user_text}\n{row.reply}",
                },
            )
        return Episode(row.id, session_id, row.created_at, row.user_text, row.reply)

    async def search(
        self, query: str, *, limit: int = 2, exclude_session: str | None = None
    ) -> list[Episode]:
        match = fts_query(query)
        if match is None:
            return []
        since = utcnow() - timedelta(days=RECALL_WINDOW_DAYS)
        sql = (
            "SELECT e.id, e.session_id, e.created_at, e.user_text, e.reply "
            "FROM episodes_fts f JOIN episodes e ON e.id = f.episode_id "
            "WHERE episodes_fts MATCH :match AND e.created_at >= :since "
            + ("AND e.session_id != :exclude " if exclude_session else "")
            + "ORDER BY bm25(episodes_fts) LIMIT :limit"
        )
        params: dict[str, object] = {
            "match": match,
            # SQLAlchemy stores SQLite datetimes as naive UTC text in this format.
            "since": since.strftime("%Y-%m-%d %H:%M:%S.%f"),
            "limit": limit,
        }
        if exclude_session:
            params["exclude"] = exclude_session
        async with self._db.session() as s:
            rows = (await s.exec(text(sql), params=params)).all()  # type: ignore[call-overload]
        episodes: list[Episode] = []
        for row in rows:
            created = row[2] if isinstance(row[2], datetime) else datetime.fromisoformat(row[2])
            episodes.append(Episode(row[0], row[1], created, row[3], row[4]))
        return episodes

    async def delete_session(self, session_id: str) -> None:
        async with self._db.session() as s:
            await s.exec(  # type: ignore[call-overload]
                text("DELETE FROM episodes_fts WHERE session_id = :s"), params={"s": session_id}
            )
            await s.exec(  # type: ignore[call-overload]
                text("DELETE FROM episodes WHERE session_id = :s"), params={"s": session_id}
            )


def describe(episode: Episode) -> str:
    day = episode.created_at.strftime("%d %b")
    asked = " ".join(episode.user_text.split())[:160]
    answered = " ".join(episode.reply.split())[:200]
    if not answered:
        return f"On {day} you asked “{asked}”"
    return f"On {day} you asked “{asked}” and I answered “{answered}”"
