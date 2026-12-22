"""The ``web`` server: search via ddgs, readable text via trafilatura, and no requests to the
local network (offline: DNS and DuckDuckGo are faked, HTTP is mocked with respx)."""

from __future__ import annotations

import asyncio
import socket
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx

from santro.tools.sdk import Tier, ToolError
from santro.tools.sdk.server import TestingClient
from santro.tools.servers import web_server
from santro.tools.servers.web_server import SearchResult, check_public_url, server

ARTICLE = """<html><head><title>Solar on the roof</title></head><body>
<nav>Home | About | Contact</nav>
<article><h1>Solar on the roof</h1>
<p>Today we installed twelve solar panels on the office roof. They should cover most of our
daytime power use, and the inverter reports output to a small dashboard in the hallway.</p>
<p>The whole project took three weeks from quote to switch-on, and the subsidy paperwork was the
slowest part. We will publish the first month of numbers in January.</p></article>
<footer>© Example Blog</footer></body></html>"""

DNS = {
    "example.com": ["93.184.215.14"],
    "blog.example.com": ["93.184.215.14"],
    "router.example.com": ["192.168.1.1"],
    "mixed.example.com": ["93.184.215.14", "10.0.0.5"],
}


@pytest.fixture(autouse=True)
def fake_dns(monkeypatch: pytest.MonkeyPatch) -> None:
    async def resolve(host: str) -> list[str]:
        if host not in DNS:
            raise ToolError("not_found", f"Can't find the site {host}")
        return DNS[host]

    monkeypatch.setattr(web_server, "_resolve", resolve)


@pytest.fixture
async def web(tmp_path: Path) -> AsyncIterator[TestingClient]:
    client = server.testing_client(home=tmp_path)
    yield client
    await client.aclose()


def test_tiers() -> None:
    assert {d.name: (d.tier, d.untrusted_output, d.sends) for d in server.definitions()} == {
        "search": (Tier.READ, True, ("query",)),
        "fetch": (Tier.READ, True, ("url",)),
    }


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1/admin",
        "http://localhost:8080",
        "http://169.254.169.254/latest/meta-data",
        "http://[::1]/",
        "http://[::ffff:10.0.0.1]/",
        "http://10.1.2.3/",
        "http://router.example.com/",
        "http://mixed.example.com/",
        "http://printer.local/",
    ],
)
async def test_local_network_is_refused(url: str) -> None:
    with pytest.raises(ToolError) as excinfo:
        await check_public_url(url)
    assert excinfo.value.code == "permission"


@pytest.mark.parametrize(
    "url", ["file:///etc/passwd", "ftp://example.com/x", "javascript:alert(1)"]
)
async def test_other_schemes_are_refused(url: str) -> None:
    with pytest.raises(ToolError) as excinfo:
        await check_public_url(url)
    assert excinfo.value.code == "invalid_args"


@respx.mock
async def test_fetch_extracts_readable_text(web: TestingClient) -> None:
    respx.get("https://blog.example.com/solar").mock(
        return_value=httpx.Response(
            200, text=ARTICLE, headers={"content-type": "text/html; charset=utf-8"}
        )
    )
    page = await web.call("fetch", url="blog.example.com/solar")
    assert page.title == "Solar on the roof"
    assert "twelve solar panels" in page.text
    assert "Home | About" not in page.text
    assert not page.truncated
    short = await web.call("fetch", url="https://blog.example.com/solar", max_chars=200)
    assert short.truncated and len(short.text) == 200


@respx.mock
async def test_redirects_are_checked_hop_by_hop(web: TestingClient) -> None:
    respx.get("https://example.com/go").mock(
        return_value=httpx.Response(302, headers={"location": "http://192.168.1.1/admin"})
    )
    with pytest.raises(ToolError) as excinfo:
        await web.call("fetch", url="https://example.com/go")
    assert excinfo.value.code == "permission"
    assert not respx.calls.last.request.url.host.startswith("192.168")


@respx.mock
async def test_fetch_rejects_non_pages_and_errors(web: TestingClient) -> None:
    respx.get("https://example.com/file.zip").mock(
        return_value=httpx.Response(200, content=b"PK", headers={"content-type": "application/zip"})
    )
    respx.get("https://example.com/missing").mock(return_value=httpx.Response(404))
    respx.get("https://example.com/slow").mock(side_effect=httpx.ConnectTimeout("slow"))
    for url, code in [
        ("https://example.com/file.zip", "invalid_args"),
        ("https://example.com/missing", "unavailable"),
        ("https://example.com/slow", "timeout"),
    ]:
        with pytest.raises(ToolError) as excinfo:
            await web.call("fetch", url=url)
        assert excinfo.value.code == code, url


async def test_search(web: TestingClient, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[tuple[str, int]] = []

    def fake(query: str, n: int) -> list[SearchResult]:
        seen.append((query, n))
        return [SearchResult(title="Python 3.14.1", url="https://python.org", snippet="released")]

    monkeypatch.setattr(web_server, "_search_sync", fake)
    results = await web.call("search", query="  latest python  ", n=3)
    assert seen == [("latest python", 3)]
    assert results[0].url == "https://python.org"

    def broken(query: str, n: int) -> list[SearchResult]:
        raise RuntimeError("rate limited")

    monkeypatch.setattr(web_server, "_search_sync", broken)
    with pytest.raises(ToolError) as excinfo:
        await web.call("search", query="anything")
    assert excinfo.value.code == "unavailable"


def test_search_maps_ddgs_rows(monkeypatch: pytest.MonkeyPatch) -> None:
    import ddgs

    class FakeDDGS:
        def text(self, query: str, max_results: int) -> list[dict[str, str]]:
            return [
                {"title": " A ", "href": "https://a.example", "body": " snippet "},
                {"title": "no link", "body": "dropped"},
            ]

    monkeypatch.setattr(ddgs, "DDGS", FakeDDGS)
    assert web_server._search_sync("q", 5) == [
        SearchResult(title="A", url="https://a.example", snippet="snippet")
    ]


async def test_a_name_that_moves_to_the_local_network_gets_no_request(
    web: TestingClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The check sees a public address, the connection a private one (DNS rebinding)."""
    received: list[bytes] = []

    async def router(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        received.append(await reader.read(1000))
        writer.close()

    real = socket.getaddrinfo

    def rebound(host: Any, *args: Any, **kwargs: Any) -> Any:
        local = host in ("example.com", b"example.com")
        return real("127.0.0.1" if local else host, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", rebound)
    async with await asyncio.start_server(router, "127.0.0.1", 0) as listener:
        port = listener.sockets[0].getsockname()[1]
        with pytest.raises(ToolError) as excinfo:
            await web.call("fetch", url=f"http://example.com:{port}/")
        await asyncio.sleep(0.05)
    assert excinfo.value.code == "permission" and "own network" in excinfo.value.message
    assert b"".join(received) == b""
