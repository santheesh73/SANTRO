"""Remove secrets and quoted outside content from the episodes stored so far

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-22 18:05:00.000000

Data only, no schema change. Episodes come back in the prompts of later chats. Until now they
kept what the user typed word for word, and replies that may quote a web page, an email or a file.
New rows are cleaned when they are written (``santro.memory.episodic``).
"""

from __future__ import annotations

import json
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from santro.memory.redaction import redact_secrets

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

READ_OUTSIDE_CONTENT = {
    "browser.read_page",
    "browser.search",
    "fs.read",
    "fs.search",
    "github.ci_logs",
    "github.issues",
    "github.pulls",
    "google.list_events",
    "google.read_email",
    "google.search_email",
    "shell.run",
    "web.fetch",
    "web.search",
}
"""The tools that returned outside content when these rows were written."""


def upgrade() -> None:
    db = op.get_bind()
    db.execute(sa.text("PRAGMA secure_delete = ON"))  # overwrite the old text on disk
    rows = db.execute(sa.text("SELECT id, session_id, user_text, reply, tools FROM episodes")).all()
    db.execute(sa.text("DELETE FROM episodes_fts"))
    for row in rows:
        user_text = redact_secrets(row.user_text or "")
        outside = READ_OUTSIDE_CONTENT & set(json.loads(row.tools or "[]") or [])
        reply = "" if outside else redact_secrets(row.reply or "")
        db.execute(
            sa.text("UPDATE episodes SET user_text = :user_text, reply = :reply WHERE id = :id"),
            {"id": row.id, "user_text": user_text, "reply": reply},
        )
        db.execute(
            sa.text(
                "INSERT INTO episodes_fts (episode_id, session_id, text) "
                "VALUES (:id, :session, :text)"
            ),
            {"id": row.id, "session": row.session_id, "text": f"{user_text}\n{reply}"},
        )
    db.execute(sa.text("INSERT INTO episodes_fts (episodes_fts) VALUES ('optimize')"))
    summaries = db.execute(
        sa.text("SELECT key, value FROM kv_state WHERE namespace = 'working_summary'")
    ).all()
    for key, value in summaries:
        db.execute(
            sa.text(
                "UPDATE kv_state SET value = :value "
                "WHERE namespace = 'working_summary' AND key = :key"
            ),
            {"key": key, "value": json.dumps(_clean_summary(json.loads(value or "null")))},
        )


def _clean_summary(value: object) -> object:
    if isinstance(value, dict) and isinstance(value.get("text"), str):
        return {**value, "text": redact_secrets(value["text"])}
    return value


def downgrade() -> None:
    """Nothing to undo: the removed text is gone on purpose."""
