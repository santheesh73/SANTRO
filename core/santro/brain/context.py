"""Prompt assembly with a token budget: persona + profile facts + memories + recent turns.

System prompt order: persona (identity and the safety rules) → voice-mode style overlay → tool
rules → spoken-reply rule → summary. The overlay sits after the persona and before the tool
rules, and a closing line says the rules win over style, so a mode can only change wording.

Budget order when trimming: oldest history first, then memories; the persona, the overlay, the
tool rules and the current message are always kept.

:func:`fit_messages` then keeps every later call of a run inside the model's window, because tool
results pile up after the first one.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from importlib import resources
from typing import Any, Literal
from zoneinfo import ZoneInfo

from santro.api.schemas import Fact, Message, Profile, Settings
from santro.brain.llm import CONTEXT_WINDOW, ChatMessage

RouteMode = Literal["chitchat", "agent", "cloud"]

CONTEXT_BUDGET: dict[Profile, int] = {"turbo": 8192, "balanced": 6144, "lite": 3072}
"""Most tokens the conversation itself may take per profile (long prompts are slow without a GPU).
Tool definitions come on top, and :data:`PROMPT_LIMIT` caps the two together."""
REPLY_RESERVE = 1024
PROMPT_LIMIT = CONTEXT_WINDOW - REPLY_RESERVE
"""Everything sent to a local model (messages + tool definitions) must fit in this."""
TOOL_BUDGET = 3000
"""Tokens for tool definitions (about 22 of the built-in tools)."""
_DIGITS = re.compile(r"[0-9]")
_MARKS = re.compile(r"[!-/:-@\[-`{-~]")
SHORTENED_FLOOR = 600
"""Characters that always survive when a long message is shortened."""
HISTORY_TURNS = 20
STYLE_GUARD = (
    "The mode above changes only your wording and tone. Facts, tool results, approvals, safety "
    "rules and honesty are exactly the same in every mode."
)
MAX_MEMORIES = 6


def load_prompt(name: str) -> str:
    return resources.files("santro.brain.prompts").joinpath(f"{name}.md").read_text("utf-8")


def estimate_tokens(text: str) -> int:
    """Cheap estimate of Qwen's token count, checked against its tokenizer: about right for
    prose, a little high for code and JSON. Digits are a token each, and scripts like Tamil and
    Hindi take more than one token per character."""
    digits = len(_DIGITS.findall(text))
    marks = len(_MARKS.findall(text))
    other = 0 if text.isascii() else sum(not c.isascii() for c in text)
    plain = len(text) - digits - marks - other
    return plain // 4 + digits + (marks * 3 + other * 7) // 5 + 4


def tools_tokens(definitions: Sequence[Mapping[str, Any]] | None) -> int:
    return sum(estimate_tokens(json.dumps(d, ensure_ascii=False)) for d in definitions or ())


def message_tokens(message: ChatMessage) -> int:
    calls = message.get("tool_calls")
    return estimate_tokens(str(message.get("content") or "")) + (
        estimate_tokens(json.dumps(calls, ensure_ascii=False)) if calls else 0
    )


_UNTRUSTED_END = "\n</untrusted>"


def shorten(content: str, limit: int, *, keep_end: bool = False) -> str:
    """At most ~``limit`` characters of ``content``. An ``<untrusted>`` block stays closed, so
    text after it can't be mistaken for part of it."""
    if len(content) <= limit:
        return content
    end = _UNTRUSTED_END if content.endswith(_UNTRUSTED_END) else ""
    body = content.removesuffix(end)
    note = "\n…[shortened to fit]"
    if not keep_end:
        return body[:limit] + note + end
    head = limit * 2 // 3
    return f"{body[:head]}{note}\n{body[-(limit - head) :]}{end}"


def fit_messages(messages: Sequence[ChatMessage], limit: int) -> list[ChatMessage]:
    """``messages`` cut down to ``limit`` tokens, least useful first: older tool results, then the
    oldest turns, then the latest tool results, then the middle of the user's own message. The
    system prompt is never touched, and a tool call always keeps its result."""
    fitted = list(messages)

    def excess() -> int:
        return sum(message_tokens(m) for m in fitted) - limit

    def cut(index: int, *, keep_end: bool = False) -> None:
        over = excess()
        if over > 0:
            content = str(fitted[index].get("content") or "")
            size = max(SHORTENED_FLOOR, len(content) - over * 4 - 60)
            fitted[index] = {
                **fitted[index],
                "content": shorten(content, size, keep_end=keep_end),
            }

    if excess() <= 0:
        return fitted
    user = max((i for i, m in enumerate(fitted) if m["role"] == "user"), default=0)
    last_call = max((i for i, m in enumerate(fitted) if m.get("tool_calls")), default=len(fitted))
    results = [i for i, m in enumerate(fitted) if m["role"] == "tool"]
    for index in (i for i in results if i < last_call):
        cut(index)
    while user > 1 and excess() > 0:
        fitted.pop(1)
        user -= 1
        results = [i - 1 for i in results]
        last_call -= 1
    for index in (i for i in results if i > last_call):
        cut(index)
    if fitted[user]["role"] == "user":
        cut(user, keep_end=True)
    return fitted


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
    tool_tokens: int = 0,
    now: datetime | None = None,
) -> BuiltContext:
    """Assemble the chat messages for one LLM call within ``budget_tokens`` (default: the
    profile's budget, or what the tool definitions leave of the model's window if less)."""
    budget = budget_tokens or min(CONTEXT_BUDGET[settings.profile], PROMPT_LIMIT - tool_tokens)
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
