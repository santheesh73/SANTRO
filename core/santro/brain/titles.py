"""Auto-title sessions after their first exchange (emits ``session.updated``)."""

from __future__ import annotations

import re

import structlog

from santro.api.errors import SantroError
from santro.brain.context import load_prompt
from santro.brain.llm import LLMClient
from santro.bus.events import RunStatus
from santro.sessions.manager import DEFAULT_TITLE, SessionManager
from santro.sessions.runs import RunContext

log = structlog.get_logger(__name__)

TITLE_TIMEOUT_S = 6.0
MAX_TITLE_CHARS = 60


def heuristic_title(text: str) -> str:
    words = re.sub(r"\s+", " ", text).strip().split(" ")
    title = " ".join(words[:6])
    if len(words) > 6:
        title += "…"
    return clean_title(title) or DEFAULT_TITLE


def clean_title(raw: str) -> str:
    line = next((ln for ln in raw.strip().splitlines() if ln.strip()), "")
    line = re.sub(r"^(title\s*:\s*)", "", line.strip(), flags=re.I)
    line = line.strip(" \"'`*#.")
    if len(line) > MAX_TITLE_CHARS:
        line = line[: MAX_TITLE_CHARS - 1].rstrip() + "…"
    return line[:1].upper() + line[1:] if line else ""


class Titler:
    """``RunManager.on_finished`` hook."""

    def __init__(self, sessions: SessionManager, llm: LLMClient | None) -> None:
        self._sessions = sessions
        self._llm = llm

    async def __call__(self, ctx: RunContext, status: RunStatus) -> None:
        if status != "succeeded" or not ctx.replied or ctx.channel == "system":
            return
        session = await self._sessions.get(ctx.session_id)
        if session.title != DEFAULT_TITLE:
            return
        if ctx.route == "fast":  # keep the fast path LLM-free end to end
            title = heuristic_title(ctx.content)
        else:
            title = await self._generate(ctx.content, ctx.reply_text, ctx.run_id)
        current = await self._sessions.get(ctx.session_id)
        if current.title == DEFAULT_TITLE:  # the user may have renamed it meanwhile
            await self._sessions.update(ctx.session_id, title=title)

    async def _generate(self, user_text: str, reply: str, run_id: str) -> str:
        if self._llm is None:
            return heuristic_title(user_text)
        role = "router" if self._llm.has_router_model() else "main"
        try:
            completion = await self._llm.complete(
                [
                    {"role": "system", "content": load_prompt("title")},
                    {
                        "role": "user",
                        "content": f"User: {user_text[:500]}\nAssistant: {reply[:300]}",
                    },
                ],
                role=role,
                timeout_s=TITLE_TIMEOUT_S,
                run_id=run_id,
                temperature=0.2,
                max_tokens=16,
            )
        except SantroError as exc:
            log.info("titles.fallback", reason=exc.code)
            return heuristic_title(user_text)
        return clean_title(completion.content) or heuristic_title(user_text)
