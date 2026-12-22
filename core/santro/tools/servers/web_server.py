"""``web`` tool server: free web search (DuckDuckGo via ``ddgs``) and readable page text
(``trafilatura``). Both return outside content, so both are ``untrusted_output``.

``fetch`` only goes to the public internet. Every hop, including each redirect, must be
``http(s)``, and its host must resolve only to public addresses. ``localhost``, private ranges
(10/8, 192.168/16, …), link-local, and the cloud metadata address are refused, so a page or prompt
can't make Santro read your router, NAS or other local services.
"""

from __future__ import annotations

import asyncio
import ipaddress
import re
import socket
from typing import Any
from urllib.parse import urljoin, urlparse

import httpx
from pydantic import BaseModel, Field

from santro.tools.sdk import Tier, ToolContext, ToolError, ToolServer

server = ToolServer("web")

MAX_BYTES = 3 * 1024 * 1024
MAX_REDIRECTS = 5
FETCH_TIMEOUT_S = 20.0
USER_AGENT = "Mozilla/5.0 (compatible; Santro/0.1; personal assistant)"
_OTHER_SCHEME = re.compile(r"^[a-z][a-z0-9+.-]*:(?!\d)", re.IGNORECASE)
TEXTUAL = ("text/html", "application/xhtml+xml", "text/plain", "application/xml", "text/xml")


class SearchResult(BaseModel):
    title: str
    url: str
    snippet: str


class Page(BaseModel):
    url: str
    title: str | None
    text: str
    truncated: bool


# ----------------------------------------------------------------------------- safety


def _blocked_ip(address: str) -> bool:
    ip = ipaddress.ip_address(address)
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return not ip.is_global or ip.is_multicast


async def _resolve(host: str) -> list[str]:
    try:
        infos = await asyncio.get_running_loop().getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise ToolError("not_found", f"Can't find the site {host}") from exc
    return sorted({str(info[4][0]) for info in infos})


async def check_public_url(url: str) -> str:
    """The URL if it is http(s) to a public host; ``ToolError(permission)`` otherwise."""
    parsed = urlparse(url.strip())
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ToolError("invalid_args", "Only http(s) web addresses can be fetched")
    host = parsed.hostname
    if host == "localhost" or host.endswith((".localhost", ".local", ".internal")):
        raise ToolError("permission", f"{host} is on your own network; web.fetch won't go there")
    addresses = [host] if _is_ip_literal(host) else await _resolve(host)
    if not addresses or any(_blocked_ip(a) for a in addresses):
        raise ToolError("permission", f"{host} is on your own network; web.fetch won't go there")
    return parsed.geturl()


def _is_ip_literal(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return False
    return True


# ----------------------------------------------------------------------------- search


def _search_sync(query: str, n: int) -> list[SearchResult]:
    from ddgs import DDGS

    rows = DDGS().text(query, max_results=n) or []
    return [
        SearchResult(
            title=str(row.get("title", "")).strip(),
            url=str(row.get("href") or row.get("url") or ""),
            snippet=str(row.get("body", "")).strip(),
        )
        for row in rows
        if row.get("href") or row.get("url")
    ]


@server.tool(
    tier=Tier.READ,
    untrusted_output=True,
    timeout_s=25,
    sends=("query",),
    description="Search the web (DuckDuckGo) and return titles, links and snippets.",
)
async def search(
    ctx: ToolContext,
    query: str = Field(min_length=1, max_length=400),
    n: int = Field(5, ge=1, le=10),
) -> list[SearchResult]:
    try:
        return await asyncio.to_thread(_search_sync, query.strip(), n)
    except Exception as exc:  # ddgs raises its own errors for rate limits and network trouble
        ctx.log.warning("web.search_failed", error=type(exc).__name__)
        raise ToolError(
            "unavailable", f"Web search isn't available right now ({type(exc).__name__})"
        ) from exc


# ----------------------------------------------------------------------------- fetch


def extract(html: str, url: str) -> tuple[str | None, str]:
    """(title, readable text) from an HTML page."""
    import trafilatura

    text = trafilatura.extract(html, url=url, include_comments=False, include_tables=True) or ""
    meta = trafilatura.extract_metadata(html)
    title = meta.title if meta is not None and meta.title else None
    return title, text.strip()


async def _check_peer(event: str, info: dict[str, Any]) -> None:
    """httpcore trace hook: the address actually connected to, before the request is sent. A
    name can resolve to a public address when it is checked and to a private one a moment later."""
    if event == "connection.connect_tcp.complete":
        stream = info["return_value"]
        address = str(stream.get_extra_info("server_addr")[0]).partition("%")[0]
        if _blocked_ip(address):
            await stream.aclose()
            raise ToolError("permission", "That address is on your own network")


async def _get(http: httpx.AsyncClient, url: str) -> httpx.Response:
    """GET following redirects by hand, checking every hop is public."""
    current = await check_public_url(url)
    for _ in range(MAX_REDIRECTS + 1):
        request = http.build_request(
            "GET", current, headers={"User-Agent": USER_AGENT}, extensions={"trace": _check_peer}
        )
        response = await http.send(request, stream=True, follow_redirects=False)
        if response.is_redirect and "location" in response.headers:
            await response.aclose()
            current = await check_public_url(urljoin(current, response.headers["location"]))
            continue
        return response
    raise ToolError("unavailable", "Too many redirects")


@server.tool(
    tier=Tier.READ,
    untrusted_output=True,
    timeout_s=30,
    sends=("url",),
    description="Fetch a public web page and return its readable text (no scripts, no ads).",
)
async def fetch(
    ctx: ToolContext,
    url: str = Field(min_length=1, max_length=2000),
    max_chars: int = Field(8000, ge=200, le=50_000),
) -> Page:
    if "://" not in url:
        if _OTHER_SCHEME.match(url):  # javascript:, file:, data:…
            raise ToolError("invalid_args", "Only http(s) web addresses can be fetched")
        url = f"https://{url}"
    try:
        async with httpx.AsyncClient(timeout=FETCH_TIMEOUT_S, trust_env=False) as http:
            response = await _get(http, url)
            try:
                if response.status_code >= 400:
                    raise ToolError("unavailable", f"The site answered {response.status_code}")
                kind = response.headers.get("content-type", "").split(";")[0].strip().lower()
                if kind and not kind.startswith(TEXTUAL):
                    raise ToolError("invalid_args", f"That's not a web page ({kind})")
                body = bytearray()
                async for chunk in response.aiter_bytes():
                    body.extend(chunk)
                    if len(body) > MAX_BYTES:
                        break
                final_url = str(response.url)
                encoding = response.encoding or "utf-8"
            finally:
                await response.aclose()
    except httpx.TimeoutException as exc:
        raise ToolError("timeout", "The site didn't answer in time") from exc
    except httpx.HTTPError as exc:
        raise ToolError("unavailable", f"Couldn't reach the site ({type(exc).__name__})") from exc
    html = bytes(body).decode(encoding, errors="replace")
    if kind == "text/plain":
        title, text = None, html.strip()
    else:
        title, text = await asyncio.to_thread(extract, html, final_url)
    if not text:
        raise ToolError("not_found", "No readable text on that page")
    truncated = len(text) > max_chars
    return Page(url=final_url, title=title, text=text[:max_chars], truncated=truncated)


if __name__ == "__main__":
    server.run()
