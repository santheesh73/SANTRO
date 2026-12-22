"""Router: fast path → router model (or rules on lite) → ``chitchat | agent | cloud``.

The contract's ``Route`` has no ``chitchat``: chitchat runs are reported as ``agent`` (they just
don't get tools). ``cloud`` is only chosen when cloud is enabled; otherwise it falls back to
``agent``.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Literal

import structlog

from santro.api.errors import SantroError
from santro.api.schemas import Route, Settings
from santro.brain.context import load_prompt
from santro.brain.fastpath import FastPath, Intent
from santro.brain.llm import LLMClient
from santro.brain.toolselect import shape_hints

log = structlog.get_logger(__name__)

ROUTER_TIMEOUT_S = 1.5
Mode = Literal["fast", "chitchat", "agent", "cloud"]

_ACTION_WORDS = re.compile(
    r"\b(open|close|launch|run|execute|search|find|look up|lookup|google|browse|read|write|"
    r"create|delete|remove|move|rename|send|email|mail|inbox|reply|draft|calendar|meeting|event|"
    r"schedule|remind|todo|note|notes|file|files|folder|document|pdf|github|repo|issue|pull|pr|"
    r"ci|build|deploy|commit|branch|test|tests|weather|news|price|stock|download|install|"
    r"summari[sz]e|translate|compare|plan|my|yesterday|today|tomorrow|last week|latest|current|"
    r"running|format|mark|done|readme)\b"
)
_CHITCHAT = re.compile(
    r"^(how are you|how's it going|what's up|who are you|what are you|what can you do|"
    r"tell me a joke|tell me something|good night|good job|nice|cool|ok|okay|lol|haha|"
    r"i'm (tired|bored|happy|sad)|what do you think|do you like)\b"
)


@dataclass(frozen=True, slots=True)
class Decision:
    route: Route
    mode: Mode
    intent: Intent | None = None
    reason: str = ""


def rules_classify(text: str) -> Literal["chitchat", "agent"]:
    """Heuristic for profiles without a router model."""
    lowered = text.lower().strip()
    if _CHITCHAT.match(lowered):
        return "chitchat"
    if _ACTION_WORDS.search(lowered) or shape_hints(lowered):
        return "agent"
    return "chitchat" if len(lowered.split()) <= 12 else "agent"


def parse_router_reply(raw: str) -> Literal["chitchat", "agent", "cloud"] | None:
    match = re.search(r"\{.*\}", raw, flags=re.S)
    if not match:
        return None
    try:
        value = json.loads(match.group(0)).get("route")
    except (json.JSONDecodeError, AttributeError):
        return None
    return value if value in ("chitchat", "agent", "cloud") else None


class Router:
    def __init__(self, llm: LLMClient, fastpath: FastPath | None = None) -> None:
        self.llm = llm
        self.fastpath = fastpath or FastPath()

    async def decide(
        self,
        text: str,
        settings: Settings,
        *,
        override: Route | None = None,
        run_id: str | None = None,
    ) -> Decision:
        if override == "fast":
            intent = self.fastpath.match(text, settings)
            if intent is not None:
                return Decision("fast", "fast", intent, "forced fast")
            return Decision("fast", "chitchat", None, "forced fast, no intent: plain reply")
        if override == "agent":
            return Decision("agent", "agent", None, "forced agent")
        if override == "cloud":
            if settings.cloud.enabled:
                return Decision("cloud", "cloud", None, "forced cloud")
            return Decision("agent", "agent", None, "cloud requested but disabled")

        intent = self.fastpath.match(text, settings)
        if intent is not None:
            return Decision("fast", "fast", intent, f"intent {intent.name}")

        if not self.llm.has_router_model():
            mode = rules_classify(text)
            return Decision("agent", mode, None, f"rules: {mode}")

        try:
            completion = await self.llm.complete(
                [
                    {"role": "system", "content": load_prompt("router")},
                    {"role": "user", "content": text[:2000]},
                ],
                role="router",
                json_mode=True,
                timeout_s=ROUTER_TIMEOUT_S,
                run_id=run_id,
                temperature=0,
                max_tokens=20,
            )
        except SantroError as exc:
            log.info("router.fallback", reason=exc.code)
            return Decision("agent", "agent", None, f"router {exc.code}: fallback agent")
        label = parse_router_reply(completion.content)
        if label is None:
            return Decision("agent", "agent", None, "router reply unparseable: fallback agent")
        if label == "cloud" and not settings.cloud.enabled:
            return Decision("agent", "agent", None, "router chose cloud but it is disabled")
        if label == "cloud":
            return Decision("cloud", "cloud", None, "router: cloud")
        return Decision("agent", label, None, f"router: {label}")
