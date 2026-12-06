"""Prompt assembly with a token budget: persona + profile facts + memories + recent turns.

System prompt order: persona (identity and the safety rules) → voice-mode style overlay → tool
rules → spoken-reply rule → summary. The overlay sits after the persona and before the tool
rules, and a closing line says the rules win over style, so a mode can only change wording.

Budget order when trimming: oldest history first, then memories; the persona, the overlay, the
tool rules and the current message are always kept.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from importlib import resources
from typing import Literal
from zoneinfo import ZoneInfo

from santro.api.schemas import Fact, Message, Profile, Settings
from santro.brain.llm import ChatMessage

RouteMode = Literal["chitchat", "agent", "cloud"]

CONTEXT_BUDGET: dict[Profile, int] = {"turbo": 8192, "balanced": 6144, "lite": 3072}
"""Prompt tokens per profile (the rest of the model's window is left for the answer)."""
HISTORY_TURNS = 20
STYLE_GUARD = (
    "The mode above changes only your wording and tone. Facts, tool results, approvals, safety "
    "rules and honesty are exactly the same in every mode."
)
MAX_MEMORIES = 6


def load_prompt(name: str) -> str:
    return resources.files("santro.brain.prompts").joinpath(f"{name}.md").read_text("utf-8")


def estimate_tokens(text: str) -> int:
    """Cheap, model-agnostic estimate (~4 characters per token)."""
    return len(text) // 4 + 4


def format_now(settings: Settings, now: datetime | None = None) -> str:
    current = (now or datetime.now(ZoneInfo(settings.user.timezone))).astimezone(
        ZoneInfo(settings.user.timezone)
    )
    return current.strftime("%A %d %B %Y, %H:%M")


def render_persona(
    settings: Settings,
    profile_facts: Sequence[Fact],
    memories: Sequence[str],
    now: datetime | None = None,
) -> str:
    facts = "; ".join(f"{f.key}: {f.content}" if f.key else f.content for f in profile_facts)
    replacements = {
        "{user.name}": settings.user.name,
        "{user.timezone}": settings.user.timezone,
        "{now}": format_now(settings, now),
        "{profile_facts}": facts or "none yet",
        "{memories}": " | ".join(memories) or "none",
    }
    text = load_prompt("persona")
    for placeholder, value in replacements.items():
        text = text.replace(placeholder, value)
    return text.strip()


@dataclass(frozen=True, slots=True)
class BuiltContext:
    messages: list[ChatMessage]
    history_used: int
    memories_used: int
    estimated_tokens: int


def build_messages(
    *,
    settings: Settings,
    mode: RouteMode,
    user_text: str,
    history: Sequence[Message],
    profile_facts: Sequence[Fact],
    memories: Sequence[str],
    voice: bool,
    summary: str | None = None,
    style: str | None = None,
    budget_tokens: int | None = None,
    now: datetime | None = None,
) -> BuiltContext:
    """Assemble the chat messages for one LLM call within ``budget_tokens``."""
    budget = budget_tokens or CONTEXT_BUDGET[settings.profile]
    memories = list(memories[:MAX_MEMORIES])
    turns = [m for m in history if m.role in ("user", "assistant") and m.content.strip()]

    def system_text(mems: Sequence[str]) -> str:
        parts = [render_persona(settings, profile_facts, mems, now)]
        if style:
            parts.append(style.replace("{user.name}", settings.user.name).strip())
            parts.append(STYLE_GUARD)
        if mode in ("agent", "cloud"):
            parts.append(load_prompt("agent").strip())
        if voice:
            parts.append("This reply will be spoken aloud: plain sentences, no markdown, no lists.")
        if summary:
            parts.append(f"Earlier in this conversation (summary): {summary}")
        return "\n\n".join(parts)

    fixed = estimate_tokens(user_text)
    system = system_text(memories)
    while memories and estimate_tokens(system) + fixed > budget * 0.6:
        memories.pop()
        system = system_text(memories)
    remaining = budget - estimate_tokens(system) - fixed
    kept: list[Message] = []
    for message in reversed(turns[-HISTORY_TURNS:]):
        cost = estimate_tokens(message.content)
        if cost > remaining:
            break
        kept.append(message)
        remaining -= cost
    kept.reverse()
    messages: list[ChatMessage] = [{"role": "system", "content": system}]
    messages += [{"role": m.role, "content": m.content} for m in kept]
    messages.append({"role": "user", "content": user_text})
    return BuiltContext(
        messages=messages,
        history_used=len(kept),
        memories_used=len(memories),
        estimated_tokens=budget - remaining,
    )
