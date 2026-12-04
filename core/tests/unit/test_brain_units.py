from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from santro.api.schemas import Fact, Message, MessageMeta, Settings
from santro.brain.context import build_messages, estimate_tokens, render_persona
from santro.brain.llm import _ToolCallAccumulator
from santro.brain.router import parse_router_reply, rules_classify
from santro.brain.titles import clean_title, heuristic_title
from santro.config.profiles import PROFILE_MODELS
from santro.tools.gateway import effective_tier, needs_approval
from santro.tools.types import ToolArgsError, parse_arguments, tool_name
from tests.local_tools import echo_tools

SETTINGS = Settings.model_validate(
    {
        "profile": "lite",
        "models": PROFILE_MODELS["lite"].model_dump(),
        "user": {"name": "Santheesh", "timezone": "Asia/Kolkata"},
    }
)
NOW = datetime(2026, 11, 22, 13, 20, tzinfo=UTC)


def fact(key: str | None, content: str) -> Fact:
    return Fact(
        id="fct_1",
        kind="profile" if key else "semantic",
        key=key,
        content=content,
        source="user",
        source_ref=None,
        created_at=NOW,
        updated_at=NOW,
    )


def msg(i: int, role: str, content: str) -> Message:
    return Message(
        id=f"msg_{i}",
        session_id="ses_1",
        role=role,
        content=content,  # type: ignore[arg-type]
        run_id=None,
        created_at=NOW + timedelta(seconds=i),
        meta=MessageMeta(),
    )


# ----------------------------------------------------------------------------- context


def test_persona_renders_placeholders() -> None:
    text = render_persona(SETTINGS, [fact("preferred_editor", "VS Code")], ["Likes tea"], NOW)
    assert "personal AI assistant of Santheesh" in text
    assert "Sunday 22 November 2026, 18:50 (Asia/Kolkata)" in text
    assert "preferred_editor: VS Code" in text and "Likes tea" in text
    assert "{" not in text


def test_context_modes_and_voice() -> None:
    chat = build_messages(
        settings=SETTINGS,
        mode="chitchat",
        user_text="hi",
        history=[],
        profile_facts=[],
        memories=[],
        voice=False,
        now=NOW,
    )
    agent = build_messages(
        settings=SETTINGS,
        mode="agent",
        user_text="hi",
        history=[],
        profile_facts=[],
        memories=[],
        voice=True,
        now=NOW,
    )
    assert "## Tools" not in chat.messages[0]["content"]
    assert "## Tools" in agent.messages[0]["content"]
    assert "spoken aloud" in agent.messages[0]["content"]
    assert agent.messages[-1] == {"role": "user", "content": "hi"}


def test_context_budget_drops_oldest_history_first() -> None:
    history = [
        msg(i, "user" if i % 2 == 0 else "assistant", f"turn {i} " + "x" * 400) for i in range(20)
    ]
    built = build_messages(
        settings=SETTINGS,
        mode="agent",
        user_text="latest",
        history=history,
        profile_facts=[],
        memories=["m"] * 10,
        voice=False,
        budget_tokens=1500,
        now=NOW,
    )
    kept = [m["content"] for m in built.messages[1:-1]]
    assert 0 < len(kept) < 20
    assert kept[-1].startswith("turn 19"), "the most recent turns survive"
    assert built.memories_used <= 6
    assert built.estimated_tokens <= 1500
    assert estimate_tokens("abcd" * 10) == 14


def test_context_skips_tool_and_empty_messages() -> None:
    history = [msg(0, "user", "a"), msg(1, "tool", "raw"), msg(2, "assistant", "  ")]
    built = build_messages(
        settings=SETTINGS,
        mode="chitchat",
        user_text="b",
        history=history,
        profile_facts=[],
        memories=[],
        voice=False,
        now=NOW,
    )
    assert [m["content"] for m in built.messages[1:]] == ["a", "b"]


# ----------------------------------------------------------------------------- router


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ('{"route": "chitchat"}', "chitchat"),
        ('Sure! {"route": "agent"} done', "agent"),
        ('{"route": "cloud"}', "cloud"),
        ('{"route": "space"}', None),
        ("no json here", None),
        ("{broken", None),
    ],
)
def test_parse_router_reply(raw: str, expected: str | None) -> None:
    assert parse_router_reply(raw) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("how are you", "chitchat"),
        ("tell me a joke", "chitchat"),
        ("why is the sky blue", "chitchat"),
        ("find the pdf I downloaded yesterday", "agent"),
        ("what failed in my last CI run", "agent"),
        ("summarise my unread email", "agent"),
        (" ".join(["word"] * 20), "agent"),
    ],
)
def test_rules_classify(text: str, expected: str) -> None:
    assert rules_classify(text) == expected


# ----------------------------------------------------------------------------- titles


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ('"Weekend hiking plans."', "Weekend hiking plans"),
        ("Title: router latency fix", "Router latency fix"),
        ("**CI failure triage**\nextra line", "CI failure triage"),
        ("", ""),
    ],
)
def test_clean_title(raw: str, expected: str) -> None:
    assert clean_title(raw) == expected


def test_heuristic_title() -> None:
    assert heuristic_title("what failed in my last CI run on main today") == (
        "What failed in my last CI…"
    )
    assert heuristic_title("   ") == "New chat"
    assert len(clean_title("x" * 200)) == 60


# ----------------------------------------------------------------------------- tools


def test_parse_arguments() -> None:
    assert parse_arguments('{"a": 1}') == {"a": 1}
    assert parse_arguments("") == {}
    with pytest.raises(ToolArgsError, match="not valid JSON"):
        parse_arguments("{nope")
    with pytest.raises(ToolArgsError, match="JSON object"):
        parse_arguments("[1]")


def test_tier_escalation() -> None:
    assert effective_tier("read", untrusted_origin=False) == "read"
    assert effective_tier("read", untrusted_origin=True) == "write"
    assert effective_tier("safe", untrusted_origin=True) == "write"
    assert effective_tier("dangerous", untrusted_origin=True) == "dangerous"
    assert not needs_approval("safe") and needs_approval("write") and needs_approval("dangerous")


async def test_local_tools_validate_and_invoke() -> None:
    tools = echo_tools()
    assert tools.validate("echo.say", {"text": "hi"}) == {"text": "hi"}
    with pytest.raises(ToolArgsError, match="text"):
        tools.validate("echo.say", {})
    with pytest.raises(ToolArgsError, match="Unknown tool"):
        tools.validate("nope.tool", {})
    result = await tools.invoke("echo.say", {"text": "hi"})
    assert result.content == "hi"
    assert tool_name("echo__say") == "echo.say"


# ----------------------------------------------------------------------------- llm stream parts


def test_tool_call_accumulator_merges_fragments() -> None:
    acc = _ToolCallAccumulator()
    acc.add({"index": 0, "id": "c1", "function": {"name": "echo__say", "arguments": '{"te'}})
    acc.add({"index": 0, "function": {"arguments": 'xt": "hi"}'}})
    acc.add({"index": 1, "function": {"name": "test__read", "arguments": {"text": "x"}}})
    acc.add({"index": 2, "function": {"arguments": "{}"}})  # nameless fragment: dropped
    calls = acc.calls()
    assert [(c.id, c.name, c.arguments) for c in calls] == [
        ("c1", "echo__say", '{"text": "hi"}'),
        ("call_1", "test__read", '{"text": "x"}'),
    ]


def test_loopback_bypasses_proxy(monkeypatch: pytest.MonkeyPatch) -> None:
    import urllib.request

    from santro.brain.llm import ensure_loopback_bypasses_proxy

    for name in (
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "ALL_PROXY",
        "http_proxy",
        "https_proxy",
        "all_proxy",
        "NO_PROXY",
        "no_proxy",
    ):
        monkeypatch.setenv(name, "")  # recorded, so monkeypatch restores the original
        monkeypatch.delenv(name)
    monkeypatch.setattr(
        urllib.request,
        "getproxies",
        lambda: {"http": "http://corp:8080", "https": "http://corp:8080", "no": "intranet"},
    )
    ensure_loopback_bypasses_proxy()
    import os

    assert os.environ["HTTPS_PROXY"] == "http://corp:8080", "registry proxy kept for cloud"
    assert os.environ["NO_PROXY"].split(",") == ["intranet", "localhost", "127.0.0.1", "::1"]
    import httpx

    client = httpx.AsyncClient()  # trust_env=True, like LiteLLM's
    assert (
        client._transport_for_url(httpx.URL("http://127.0.0.1:11434/api/chat")) is client._transport
    ), "loopback goes direct"
    assert (
        client._transport_for_url(httpx.URL("https://generativelanguage.googleapis.com"))
        is not client._transport
    ), "cloud still uses the proxy"


def test_tokenizers_never_download(tmp_path: Path) -> None:
    """Reproduces the Windows CI condition (tiktoken cache miss) with the network blocked."""
    import subprocess
    import sys
    import textwrap

    script = textwrap.dedent(
        """
        import os, socket
        os.environ["TIKTOKEN_CACHE_DIR"] = os.environ["EMPTY_CACHE"]   # force a cache miss
        import importlib.util
        # Simulate the Windows wheel: LiteLLM's own bundled copies are not available.
        importlib.util.find_spec = lambda name, *a: None
        def blocked(*a, **k):
            raise OSError("network blocked in test")
        socket.getaddrinfo = blocked
        from santro.brain.llm import install_offline_tokenizers
        install_offline_tokenizers()
        import tiktoken
        enc = tiktoken.get_encoding("cl100k_base")
        assert enc.encode("hello world") == [15339, 1917], enc.encode("hello world")
        import tiktoken.load as tl
        try:
            tl.read_file("https://example.invalid/not-bundled.tiktoken")
        except RuntimeError as exc:
            assert "offline-only" in str(exc)
        else:
            raise AssertionError("non-bundled download was not refused")
        print("ok")
        """
    )
    env = {**__import__("os").environ, "EMPTY_CACHE": str(tmp_path)}
    result = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        env=env,
        timeout=120,
        check=False,
    )
    assert result.stdout.strip().endswith("ok"), result.stderr[-2000:]
