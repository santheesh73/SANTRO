"""``browser`` tool server: one Playwright Chromium with a persistent profile in
``SANTRO_HOME/browser/profile`` (cookies and logins survive restarts).

Environment (optional):

* ``SANTRO_BROWSER_HEADED=1`` — show the window (default: headless).
* ``SANTRO_BROWSER_EXECUTABLE`` — use an installed Chrome/Chromium instead of Playwright's.
* ``SANTRO_SEARCH_URL`` — search endpoint template with ``{query}`` (default: DuckDuckGo HTML).

Page content is external, so ``read_page`` and ``search`` are ``untrusted_output``, and the other
tools return the page's address but none of its text, not even the title.

``click`` is ``safe`` because it only *follows links*: it loads the link's address instead of
clicking, so no script on the page runs for it. Anything else a click can do (send a form, press a
"Pay now" button) goes through ``submit``, which is ``write`` and asks first.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import re
from datetime import UTC, datetime
from typing import Any
from urllib.parse import parse_qs, quote_plus, unquote, urlparse

from pydantic import BaseModel, Field

from santro.tools.sdk import Tier, ToolContext, ToolError, ToolServer

server = ToolServer("browser")

NAV_TIMEOUT_MS = 20_000
NAV_START_WINDOW_S = 0.5
"""After a click/submit, how long to watch for a navigation to start before assuming none."""
ACTION_TIMEOUT_MS = 10_000
DEFAULT_SEARCH_URL = "https://html.duckduckgo.com/html/?q={query}"
_SELECTOR_HINT = re.compile(r"^[#.\[]|[>=\[\]:]|^(?:input|button|a|form|textarea|select)\b")


class PageUrl(BaseModel):
    url: str


class Link(BaseModel):
    text: str
    url: str


class PageText(PageUrl):
    title: str
    text: str
    truncated: bool
    links: list[Link]


class SearchResult(BaseModel):
    title: str
    url: str
    snippet: str


class Screenshot(PageUrl):
    path: str


class _Browser:
    """Lazily started Chromium + the page Santro is working in."""

    def __init__(self) -> None:
        self._playwright: Any = None
        self._context: Any = None
        self._page: Any = None

    async def page(self, ctx: ToolContext) -> Any:
        if self._page is not None and not self._page.is_closed():
            return self._page
        if self._context is None:
            await self._launch(ctx)
        pages = [p for p in self._context.pages if not p.is_closed()]
        self._page = pages[0] if pages else await self._context.new_page()
        self._page.set_default_timeout(ACTION_TIMEOUT_MS)
        self._page.set_default_navigation_timeout(NAV_TIMEOUT_MS)
        return self._page

    async def _launch(self, ctx: ToolContext) -> None:
        from playwright.async_api import Error as PlaywrightError
        from playwright.async_api import async_playwright

        profile = ctx.home / "browser" / "profile"
        profile.mkdir(parents=True, exist_ok=True)
        self._playwright = await async_playwright().start()
        try:
            self._context = await self._playwright.chromium.launch_persistent_context(
                str(profile),
                headless=os.environ.get("SANTRO_BROWSER_HEADED") != "1",
                executable_path=os.environ.get("SANTRO_BROWSER_EXECUTABLE") or None,
            )
        except PlaywrightError as exc:
            await self._playwright.stop()
            self._playwright = None
            ctx.log.warning("browser.launch_failed", error=str(exc)[:300])
            raise ToolError(
                "unavailable",
                "Chromium isn't available. Run `uv run playwright install chromium` "
                "(or set SANTRO_BROWSER_EXECUTABLE to an installed Chrome).",
            ) from exc

    async def close(self) -> None:
        if self._context is not None:
            await self._context.close()
        if self._playwright is not None:
            await self._playwright.stop()
        self._context = self._playwright = self._page = None


BROWSER = _Browser()


_OTHER_SCHEME = re.compile(r"^[a-z][a-z0-9+.-]*:(?!\d)", re.IGNORECASE)  # javascript:, data:…


def _check_url(url: str) -> str:
    """http(s) only; a bare ``example.com`` (or ``localhost:8000``) gets ``https://``."""
    url = url.strip()
    if "://" not in url:
        if _OTHER_SCHEME.match(url):
            raise ToolError("invalid_args", "Only http(s) web addresses can be opened")
        url = f"https://{url}"
    parsed = urlparse(url)
    try:
        parsed.port  # noqa: B018 - validates the port
    except ValueError as exc:
        raise ToolError("invalid_args", f"Not a valid web address: {url}") from exc
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ToolError("invalid_args", "Only http(s) web addresses can be opened")
    return parsed.geturl()


async def _guard(action: Any) -> Any:
    from playwright.async_api import Error as PlaywrightError
    from playwright.async_api import TimeoutError as PlaywrightTimeout

    try:
        return await action
    except PlaywrightTimeout as exc:
        raise ToolError("timeout", "The page didn't respond in time") from exc
    except PlaywrightError as exc:
        message = str(exc).splitlines()[0][:200]
        raise ToolError("unavailable", f"Browser error: {message}") from exc


async def _act(page: Any, action: Any) -> None:
    """Run a click/submit and, if it starts a page navigation, wait until the new page loads."""
    started = asyncio.Event()

    def on_request(request: Any) -> None:
        with contextlib.suppress(Exception):
            if request.is_navigation_request() and request.frame == page.main_frame:
                started.set()

    page.on("request", on_request)
    committed = asyncio.ensure_future(
        page.wait_for_event(
            "framenavigated", predicate=lambda f: f == page.main_frame, timeout=NAV_TIMEOUT_MS
        )
    )
    try:
        await _guard(action)
        try:
            await asyncio.wait_for(started.wait(), NAV_START_WINDOW_S)
        except TimeoutError:
            return  # handled in-page (no navigation)
        await _guard(committed)
        await _guard(page.wait_for_load_state("domcontentloaded"))
    finally:
        page.remove_listener("request", on_request)
        if not committed.done():
            committed.cancel()
        with contextlib.suppress(BaseException):
            await committed


async def _find(page: Any, target: str, role: str) -> Any:
    """The element for a CSS selector or, for plain words, the ``role`` (link, button) with that
    name, or else whatever shows that text."""
    if _SELECTOR_HINT.search(target):
        return page.locator(target).first
    named = page.get_by_role(role, name=target)
    if await _guard(named.count()):
        return named.first
    return page.get_by_text(target, exact=False).first


_LINK_ADDRESS = """el => {
    const link = el.closest('a[href]');
    const href = link ? link.getAttribute('href').trim() : '';
    return href && href !== '#' ? new URL(href, document.baseURI).href : null;
}"""
_IS_TEXT_FIELD = """el => el.matches(
    'textarea, select, [contenteditable], input:not([type=button], [type=submit], [type=image], ' +
    '[type=reset], [type=checkbox], [type=radio])')"""


@server.tool(tier=Tier.SAFE, description="Open a web page in Santro's browser.", sends=("url",))
async def open(ctx: ToolContext, url: str) -> PageUrl:
    page = await BROWSER.page(ctx)
    await _guard(page.goto(_check_url(url), wait_until="domcontentloaded"))
    return PageUrl(url=page.url)


@server.tool(
    tier=Tier.READ,
    description="Read the visible text and links of the page currently open in Santro's browser.",
    untrusted_output=True,
)
async def read_page(ctx: ToolContext, max_chars: int = Field(8000, ge=200, le=50_000)) -> PageText:
    page = await BROWSER.page(ctx)
    text = await _guard(page.inner_text("body"))
    raw_links = await _guard(
        page.eval_on_selector_all(
            "a[href]",
            "els => els.slice(0, 200).map(a => [a.innerText.trim(), a.href])",
        )
    )
    links = [Link(text=t[:120], url=u) for t, u in raw_links if t and u.startswith("http")][:30]
    return PageText(
        url=page.url,
        title=await page.title(),
        text=text[:max_chars],
        truncated=len(text) > max_chars,
        links=links,
    )


def _unwrap(href: str) -> str:
    """DuckDuckGo wraps result links (``/l/?uddg=<url>``)."""
    parsed = urlparse(href)
    target = parse_qs(parsed.query).get("uddg")
    return unquote(target[0]) if target else href


@server.tool(
    tier=Tier.READ,
    description="Search the web and return the top results (title, link, snippet).",
    untrusted_output=True,
    sends=("query",),
)
async def search(
    ctx: ToolContext,
    query: str = Field(min_length=1, max_length=300),
    max_results: int = Field(8, ge=1, le=20),
) -> list[SearchResult]:
    page = await BROWSER.page(ctx)
    template = os.environ.get("SANTRO_SEARCH_URL") or DEFAULT_SEARCH_URL
    await _guard(page.goto(template.format(query=quote_plus(query)), wait_until="domcontentloaded"))
    rows = await _guard(
        page.eval_on_selector_all(
            ".result",
            """els => els.map(r => {
                const a = r.querySelector('.result__a');
                const s = r.querySelector('.result__snippet');
                return a ? [a.innerText.trim(), a.getAttribute('href'),
                            s ? s.innerText.trim() : ''] : null;
            }).filter(Boolean)""",
        )
    )
    return [
        SearchResult(title=title, url=_unwrap(href), snippet=snippet)
        for title, href, snippet in rows[:max_results]
    ]


@server.tool(
    tier=Tier.SAFE,
    description="Click a link on the current page (by visible text or CSS selector). For buttons "
    "and forms use browser.submit.",
)
async def click(ctx: ToolContext, target: str = Field(min_length=1, max_length=300)) -> PageUrl:
    page = await BROWSER.page(ctx)
    element = await _find(page, target, "link")
    href = await _guard(element.evaluate(_LINK_ADDRESS))
    if href is None or urlparse(href).scheme not in ("http", "https"):
        raise ToolError(
            "permission",
            "That isn't a plain link, so clicking it could send something to the website. "
            "Call browser.submit with the same target instead; it asks the user first.",
        )
    await _guard(page.goto(href, wait_until="domcontentloaded", referer=page.url))
    return PageUrl(url=page.url)


@server.tool(
    tier=Tier.SAFE,
    description="Type a value into a form field, found by its label, placeholder or CSS selector.",
    sends=("value",),  # a page's script can read a field before anything is submitted
)
async def fill(
    ctx: ToolContext,
    target: str = Field(min_length=1, max_length=300),
    value: str = Field(max_length=10_000),
) -> PageUrl:
    page = await BROWSER.page(ctx)
    if _SELECTOR_HINT.search(target):
        field = page.locator(target).first
    else:
        field = page.get_by_label(target).or_(page.get_by_placeholder(target)).first
    await _guard(field.fill(value))
    return PageUrl(url=page.url)


@server.tool(
    tier=Tier.WRITE,
    description=(
        "Press a button or submit a form on the current page (sends data to the website): clicks "
        "the given button, presses Enter in the given field, or submits the first form."
    ),
)
async def submit(ctx: ToolContext, target: str | None = None) -> PageUrl:
    page = await BROWSER.page(ctx)
    if target:
        element = await _find(page, target, "button")
        is_field = await _guard(element.evaluate(_IS_TEXT_FIELD))
        await _act(page, element.press("Enter") if is_field else element.click())
    else:
        has_form = await _guard(page.evaluate("() => document.forms.length > 0"))
        if not has_form:
            raise ToolError("not_found", "There is no form on this page")
        await _act(
            page,
            page.evaluate(
                "() => { const f = document.forms[0]; "
                "f.requestSubmit ? f.requestSubmit() : f.submit(); }"
            ),
        )
    return PageUrl(url=page.url)


@server.tool(
    tier=Tier.READ, description="Save a screenshot of the current page and return its path."
)
async def screenshot(ctx: ToolContext, full_page: bool = False) -> Screenshot:
    page = await BROWSER.page(ctx)
    folder = ctx.home / "browser" / "screenshots"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{datetime.now(UTC).strftime('%Y%m%dT%H%M%S%f')}.png"
    await _guard(page.screenshot(path=str(path), full_page=full_page))
    return Screenshot(url=page.url, path=str(path))


if __name__ == "__main__":
    server.run()
