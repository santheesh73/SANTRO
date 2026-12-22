from __future__ import annotations

import itertools

import pytest

from santro.memory.embeddings import CachedEmbedder, HashingEmbedder, cosine, normalize
from santro.memory.episodic import fts_query
from santro.memory.ingest import chunk_text, is_supported
from santro.memory.profile import normalize_key
from santro.memory.redaction import contains_secret, redact_secrets
from santro.memory.writer import Candidate, parse_candidates, worth_extracting

# ----------------------------------------------------------------------------- secrets


@pytest.mark.parametrize(
    "text",
    [
        "my key is sk-proj-abcdefghijklmnop1234567890",
        "token ghp_aBcDeFgHiJkLmNoPqRsTuVwXyZ0123456789",
        "github_pat_11ABCDEFG0123456789_abcdefghijklmnopqrstuv",
        "AKIAIOSFODNN7EXAMPLE",
        "AIzaSyD-abcdefghijklmnopqrstuvwxyz012345",
        "xoxb-1234567890-abcdefghij",
        "bot 123456789:AAHdqTcvCH1vGWJxfSeofSAs0K5PALDsaw",
        "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.dozjgNryP4J3jVmNHl0w5N_XgL0n3I9PlFUP0THsR8U",
        "-----BEGIN RSA PRIVATE KEY-----",
        "4111 1111 1111 1111",
        "card 5500-0000-0000-0004",
        "my password is hunter2",
        "my password for github is hunter2",
        "the password to the wifi at home is hunter2",
        "change my github password to hunter2",
        "the wifi pin: 4821",
        "OTP is 993812",
        "d41d8cd98f00b204e9800998ecf8427e",
    ],
)
def test_secrets_detected(text: str) -> None:
    assert contains_secret(text)
    assert "[redacted]" in redact_secrets(text)


@pytest.mark.parametrize(
    "text",
    [
        "My favourite editor is VS Code",
        "I live in Chennai and work at a startup",
        "my phone has 128 GB of storage",
        "call me at 9 tomorrow",
        "the meeting is on 2026-11-22",
        "1234 5678 9012 3456",  # fails Luhn
        "I have a password manager",
        "remind me to change my password",
        "reset my password for github tomorrow",
    ],
)
def test_not_secrets(text: str) -> None:
    assert not contains_secret(text)


# ----------------------------------------------------------------------------- writer helpers


def test_worth_extracting() -> None:
    assert worth_extracting("My favourite editor is VS Code")
    assert worth_extracting("remember that I prefer tea over coffee")
    assert not worth_extracting("open vs code")
    assert not worth_extracting("what's the capital of France?")
    assert not worth_extracting("hi me")


def test_parse_candidates() -> None:
    raw = (
        'Sure: {"facts": [{"kind": "profile", "key": "Preferred Editor", "content": "VS Code"},'
        ' {"kind": "semantic", "content": "  Santheesh is building Santro.  "},'
        ' {"kind": "profile", "key": "!!!", "content": "x"},'
        ' {"kind": "other", "content": "y"}, {"kind": "semantic", "content": ""}, "junk"]}'
    )
    assert parse_candidates(raw) == [
        Candidate("profile", "VS Code", "preferred_editor"),
        Candidate("semantic", "Santheesh is building Santro."),
    ]
    assert parse_candidates("no json") == []
    assert parse_candidates('{"facts": "nope"}') == []
    assert parse_candidates("{broken") == []


def test_normalize_key() -> None:
    assert normalize_key("Preferred Editor") == "preferred_editor"
    assert normalize_key("  favourite-music! ") == "favourite_music"
    assert normalize_key("***") is None


# ----------------------------------------------------------------------------- ingest helpers


def test_chunk_text_sizes_and_overlap() -> None:
    lines = [f"line {i}: " + " ".join(["word"] * 4) for i in range(400)]
    chunks = chunk_text("\n".join(lines), chunk_tokens=200, overlap_tokens=25)
    assert len(chunks) > 5
    assert all(len(c) <= 200 * 4 for c in chunks)
    for left, right in itertools.pairwise(chunks):
        assert right.splitlines()[0] in left.splitlines(), "chunks overlap by whole lines"
    assert "line 0:" in chunks[0] and "line 399:" in chunks[-1]
    assert chunk_text("") == []
    giant = chunk_text("x" * 10_000, chunk_tokens=100, overlap_tokens=10)
    assert len(giant) > 1 and all(len(c) <= 400 for c in giant)


def test_is_supported() -> None:
    from pathlib import Path

    assert is_supported(Path("notes/todo.md"))
    assert is_supported(Path("src/app.py"))
    assert is_supported(Path("docs/spec.pdf")) and is_supported(Path("cv.docx"))
    assert not is_supported(Path("photo.jpg"))
    assert not is_supported(Path("node_modules/x/readme.md"))
    assert not is_supported(Path(".git/HEAD.md"))


# ----------------------------------------------------------------------------- episodic


def test_fts_query_is_safe() -> None:
    assert fts_query('What did I say about the "router" timeout?') == (
        '"say" OR "router" OR "timeout"'
    )
    assert fts_query("the a of") is None
    assert fts_query('x" OR 1=1 --') is None


# ----------------------------------------------------------------------------- embeddings


async def test_hashing_embedder() -> None:
    embedder = HashingEmbedder(dims=128)
    a, b, c = await embedder.embed(
        [
            "Santheesh's favourite editor is VS Code",
            "Santheesh's favourite editor is VS Code.",
            "The CI pipeline failed on Windows",
        ]
    )
    assert len(a) == 128 and abs(sum(v * v for v in a) - 1) < 1e-9
    assert cosine(a, b) > 0.99
    assert cosine(a, c) < 0.5
    assert normalize([0.0, 0.0]) == [0.0, 0.0]
    assert cosine([0.0], [1.0]) == 0.0


async def test_cached_embedder() -> None:
    calls: list[list[str]] = []

    class Counting(HashingEmbedder):
        async def embed(self, texts: object) -> list[list[float]]:
            calls.append(list(texts))  # type: ignore[call-overload]
            return await super().embed(texts)  # type: ignore[arg-type]

    cached = CachedEmbedder(Counting(), size=2)
    first = await cached.embed(["a", "b", "a"])
    again = await cached.embed(["b"])
    assert first[0] == first[2] and again[0] == first[1]
    assert calls == [["a", "b"]]
    await cached.embed(["c"])  # evicts "a"
    await cached.embed(["a"])
    assert calls[-1] == ["a"]
    assert cached.model == "hashing-256"
