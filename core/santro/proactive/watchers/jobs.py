"""``jobs``: new postings on the job feeds you add that match your keywords and locations.

    [watchers.jobs]
    enabled = true
    feeds = ["https://example.com/jobs.rss"]      # RSS, Atom or JSON Feed
    keywords = ["AI engineer", "full stack"]       # any of them, case-insensitive
    locations = ["Remote", "India"]                # any of them ("remote" also matches WFH)

A posting matches when it mentions any keyword (all postings if you list none) and any
location (any location if you list none). Each posting is reported once (by a hash of its URL).
It's ``high`` priority when its *title* matches two or more keywords. The first check of a feed
only reports its newest few matches, so turning the watcher on doesn't flood you.
"""

from __future__ import annotations

import asyncio
import hashlib
import html
import json
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

import feedparser
import httpx

from santro.proactive.sdk import NotificationDraft, Watcher, WatcherContext

FEED_TIMEOUT_S = 20.0
MAX_FEED_BYTES = 5_000_000
FIRST_RUN_LIMIT = 5
PER_CHECK_LIMIT = 10
SEEN_LIMIT = 2000
REMOTE_WORDS = ("remote", "work from home", "wfh", "anywhere", "distributed")
TAGS = re.compile(r"<[^>]+>")


@dataclass(frozen=True)
class Job:
    title: str
    url: str
    summary: str
    location: str = ""
    company: str = ""

    @property
    def key(self) -> str:
        return hashlib.sha256(self.url.strip().lower().encode()).hexdigest()[:20]


def _text(value: Any) -> str:
    raw = value if isinstance(value, str) else ""
    return " ".join(html.unescape(TAGS.sub(" ", raw)).split())


def parse_feed(body: bytes, content_type: str = "") -> list[Job]:
    """Postings from an RSS/Atom feed (feedparser) or a JSON Feed (jsonfeed.org)."""
    head = body.lstrip()[:1]
    if "json" in content_type or head in (b"{", b"["):
        return _parse_json_feed(body)
    parsed = feedparser.parse(body)
    jobs: list[Job] = []
    for entry in parsed.entries:
        url = str(entry.get("link") or "").strip()
        title = _text(entry.get("title"))
        if not url or not title:
            continue
        tags = " ".join(str(t.get("term", "")) for t in entry.get("tags", []) or [])
        location = _text(entry.get("location") or entry.get("job_location") or "")
        jobs.append(
            Job(
                title=title,
                url=url,
                summary=_text(entry.get("summary") or entry.get("description")) + f" {tags}",
                location=location,
                company=_text(entry.get("author") or entry.get("company") or ""),
            )
        )
    return jobs


def _parse_json_feed(body: bytes) -> list[Job]:
    try:
        data = json.loads(body)
    except ValueError:
        return []
    items = data.get("items", []) if isinstance(data, dict) else data
    jobs: list[Job] = []
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict):
            continue
        url = str(item.get("url") or item.get("external_url") or "").strip()
        title = _text(item.get("title"))
        if not url or not title:
            continue
        tags = " ".join(str(t) for t in item.get("tags", []) if isinstance(t, str))
        summary = _text(item.get("summary") or item.get("content_text") or item.get("content_html"))
        jobs.append(
            Job(
                title=title,
                url=url,
                summary=f"{summary} {tags}".strip(),
                location=_text(item.get("location")),
                company=_text(item.get("company") or (item.get("author") or {}).get("name")),
            )
        )
    return jobs


def keyword_hits(text: str, keywords: Sequence[str]) -> int:
    lowered = text.lower()
    return sum(1 for keyword in keywords if keyword.strip() and keyword.lower() in lowered)


def matches_location(job: Job, locations: Sequence[str]) -> bool:
    wanted = [loc.strip().lower() for loc in locations if loc.strip()]
    if not wanted:
        return True
    text = f"{job.title} {job.location} {job.summary}".lower()
    for location in wanted:
        if location == "remote" and any(word in text for word in REMOTE_WORDS):
            return True
        if location in text:
            return True
    return False


def matching(jobs: Sequence[Job], keywords: Sequence[str], locations: Sequence[str]) -> list[Job]:
    useful = [k for k in keywords if k.strip()]
    out: list[Job] = []
    for job in jobs:
        text = f"{job.title} {job.summary}"
        if useful and not keyword_hits(text, useful):
            continue
        if matches_location(job, locations):
            out.append(job)
    return out


def draft_for(job: Job, keywords: Sequence[str]) -> NotificationDraft:
    title_hits = keyword_hits(job.title, keywords)
    where = " · ".join(p for p in (job.company, job.location) if p)
    body = (where + "\n" if where else "") + (job.summary[:300] or job.url)
    return NotificationDraft(
        kind="job",
        title=f"Job: {job.title}"[:200],
        body=body.strip(),
        priority="high" if title_hits >= 2 else "normal",
        link=job.url,
        dedupe_key=f"job:{job.key}",
    )


async def fetch(ctx: WatcherContext, url: str) -> list[Job]:
    """One feed's postings; [] (and a log line) if it can't be read."""
    try:
        response = await ctx.http.get(url, timeout=FEED_TIMEOUT_S, follow_redirects=True)
        response.raise_for_status()
    except httpx.HTTPError as exc:
        ctx.log.warning("jobs.feed_unavailable", feed=url, error=type(exc).__name__)
        return []
    body = response.content[:MAX_FEED_BYTES]
    # feedparser is synchronous and can take a moment on big feeds.
    return await asyncio.to_thread(parse_feed, body, response.headers.get("content-type", ""))


async def new_matches(ctx: WatcherContext, *, state_key: str = "seen") -> list[Job]:
    """Matching postings not seen before (under ``state_key``), newest feeds first."""
    settings = ctx.settings.watchers.jobs
    if not settings.feeds:
        return []
    seen: list[str] = list(await ctx.state.get(state_key) or [])
    first_run = not seen and not await ctx.state.get(f"{state_key}:started")
    known = set(seen)
    fresh: list[Job] = []
    for url in settings.feeds:
        for job in matching(await fetch(ctx, url), settings.keywords, settings.locations):
            if job.key not in known:
                known.add(job.key)
                seen.append(job.key)
                fresh.append(job)
    await ctx.state.set(state_key, seen[-SEEN_LIMIT:])
    await ctx.state.set(f"{state_key}:started", True)
    return fresh[:FIRST_RUN_LIMIT] if first_run else fresh


class JobsWatcher(Watcher):
    name = "jobs"
    default_interval_s = 3600

    async def check(self, ctx: WatcherContext) -> list[NotificationDraft]:
        keywords = ctx.settings.watchers.jobs.keywords
        jobs = await new_matches(ctx)
        return [draft_for(job, keywords) for job in jobs[:PER_CHECK_LIMIT]]
