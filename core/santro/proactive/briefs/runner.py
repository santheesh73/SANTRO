"""Compose a brief from its sections, reply with it, store it as a ``brief`` notification and
speak it (if voice is on and it isn't quiet hours)."""

from __future__ import annotations

import asyncio
import importlib
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

import structlog

from santro.api.schemas import Settings
from santro.modes.wording import line
from santro.proactive.notify import NotificationRouter, local_now
from santro.proactive.sdk import BriefContext, BriefKind, BriefSection, NotificationDraft
from santro.sessions.runs import RunContext

log = structlog.get_logger(__name__)

SECTION_TIMEOUT_S = 20.0
SECTIONS_PACKAGE = "santro.proactive.briefs.sections"

SectionBuilder = Callable[[BriefContext], Awaitable[BriefSection | None]]
ContextFactory = Callable[[str, BriefKind], BriefContext]


@dataclass
class Brief:
    kind: BriefKind
    text: str
    speakable: str
    sections: list[BriefSection]
    skipped: list[str]


def load_section(name: str) -> SectionBuilder | None:
    """``briefs/sections/<name>.py``'s ``build``; ``None`` if that section isn't installed."""
    try:
        module = importlib.import_module(f"{SECTIONS_PACKAGE}.{name}")
    except ModuleNotFoundError as exc:
        if exc.name and (exc.name == SECTIONS_PACKAGE or exc.name.startswith(SECTIONS_PACKAGE)):
            return None
        raise
    build = getattr(module, "build", None)
    return build if callable(build) else None


class BriefRunner:
    def __init__(
        self,
        settings: Callable[[], Settings],
        context: ContextFactory,
        router: NotificationRouter,
        *,
        loader: Callable[[str], SectionBuilder | None] = load_section,
    ) -> None:
        self._settings = settings
        self._context = context
        self._router = router
        self._loader = loader

    async def compose(self, kind: BriefKind) -> Brief:
        settings = self._settings()
        sections: list[BriefSection] = []
        skipped: list[str] = []
        for name in settings.briefs.sections:
            build = self._loader(name)
            if build is None:
                skipped.append(name)
                continue
            try:
                section = await asyncio.wait_for(
                    build(self._context(name, kind)), SECTION_TIMEOUT_S
                )
            except Exception as exc:  # one broken section never sinks the brief
                log.warning("brief.section_failed", section=name, error=repr(exc)[:200])
                skipped.append(name)
                continue
            if section is not None and (section.lines or section.speakable):
                sections.append(section)
        if skipped:
            log.info("brief.sections_skipped", kind=kind, sections=skipped)
        # A ``greeting`` section, when listed, replaces the built-in opening line.
        opener = next((s for s in sections if s.name == "greeting"), None)
        if opener is not None:
            sections = [s for s in sections if s is not opener]
            greeting = " · ".join([opener.title, *opener.lines])
            spoken_greeting = opener.speakable or opener.title
        else:
            greeting = spoken_greeting = _greeting(kind, settings)
        body = "\n\n".join(
            f"**{s.title}**\n" + "\n".join(f"- {line}" for line in s.lines) for s in sections
        )
        spoken = " ".join(s.speakable.strip() for s in sections if s.speakable.strip())
        return Brief(
            kind=kind,
            text=f"{greeting}\n\n{body}" if body else f"{greeting} Nothing new to report.",
            speakable=f"{spoken_greeting} {spoken}"
            if spoken
            else f"{spoken_greeting} Nothing new to report.",
            sections=sections,
            skipped=skipped,
        )

    async def deliver(self, brief: Brief, *, dedupe_key: str) -> Any:
        title = "Morning brief" if brief.kind == "morning" else "Evening brief"
        draft = NotificationDraft(
            kind="brief", title=title, body=brief.text, priority="normal", dedupe_key=dedupe_key
        )
        return await self._router.deliver(draft, speakable=brief.speakable, speak=True)


class BriefBrain:
    """The run behind ``POST /briefs/{kind}/run`` and the scheduled briefs."""

    def __init__(self, runner: BriefRunner, kind: BriefKind) -> None:
        self.runner = runner
        self.kind = kind

    async def handle(self, ctx: RunContext) -> None:
        ctx.step("plan", f"Composing the {self.kind} brief")
        brief = await self.runner.compose(self.kind)
        await ctx.reply(brief.text, brief=self.kind, sections=[s.name for s in brief.sections])
        await self.runner.deliver(brief, dedupe_key=f"brief:{self.kind}:{ctx.run_id}")


def _greeting(kind: BriefKind, settings: Settings) -> str:
    """The opening line, in the active mode's wording (``lines.toml``)."""
    now = local_now(settings)
    name = settings.user.name
    day, date = f"{now:%A}", f"{now.day} {now:%B}"
    mode = settings.modes.active
    if kind == "morning":
        default = f"Good morning, {name}. It's {day}, {date}."
        return line(mode, "morning_greeting", default, name=name, day=day, date=date)
    return line(mode, "evening_greeting", f"Good evening, {name}.", name=name)
