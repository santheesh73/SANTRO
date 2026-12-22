"""What counts as a yes, what the approval question says, and how failures are put into words."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from pydantic import JsonValue

from santro.api.schemas import ApiError, Approval
from santro.brain.llm import unreachable_error
from santro.voice_bridge.spoken import (
    approval_answer,
    approval_question,
    failure_line,
    is_unclear_answer,
)


@pytest.mark.parametrize(
    "text",
    [
        "Yes.",
        "yes please",
        "Yes please do it.",
        "yeah go ahead",
        "Okay, do it",
        "Sure, thank you",
        "ok Santro, go ahead",
        "Yes, send it.",
        "Yes, you can.",
    ],
)
def test_a_yes_is_a_yes_all_the_way_through(text: str) -> None:
    assert approval_answer(text) is True


@pytest.mark.parametrize(
    "text",
    [
        "no",
        "Nope, cancel that",
        "don't",
        "Don’t do it",
        "never mind",
        "ok stop",
        "yes no wait",
        "sure but wait",
        "yes, but not that one",
        "No, I would rather do that one myself later today",
    ],
)
def test_any_doubt_is_a_no(text: str) -> None:
    assert approval_answer(text) is False


@pytest.mark.parametrize(
    "text",
    [
        "yes or no",
        "Say yes or no.",
        "okay what time is it",
        "yes I would like you to book a table for four at seven",
        "sure, what does it say?",
        "hmm",
    ],
)
def test_an_unclear_answer_is_asked_again(text: str) -> None:
    assert approval_answer(text) is None and is_unclear_answer(text)


@pytest.mark.parametrize("text", ["what's the weather", "play some music for me"])
def test_a_request_is_not_an_answer(text: str) -> None:
    assert approval_answer(text) is None and not is_unclear_answer(text)


def approval(args: dict[str, JsonValue], tool: str = "gmail.send_draft") -> Approval:
    now = datetime(2026, 1, 1, tzinfo=UTC)
    return Approval(
        id="apr_1",
        run_id="run_1",
        session_id="ses_1",
        action_id="act_1",
        tool=tool,
        args=args,
        tier="write",
        untrusted_origin=False,
        reason="r",
        preview=None,
        voice_allowed=True,
        status="pending",
        created_at=now,
        expires_at=now + timedelta(minutes=5),
        resolved_by=None,
    )


def test_the_question_says_what_will_happen() -> None:
    asked = approval_question(approval({"to": ["ana@example.com"], "subject": "Lunch?", "cc": []}))
    assert asked == (
        "I need your approval. Send draft: to ana@example.com, subject Lunch. Should I?"
    )
    assert approval_question(approval({}, tool="apps.lock")) == (
        "I need your approval. Lock. Should I?"
    )


def test_the_end_of_the_question_is_not_an_answer() -> None:
    asked = approval_question(approval({"text": "buy milk"}))
    for words in range(1, 5):
        assert approval_answer(" ".join(asked.split()[-words:])) is None


def test_the_question_is_honest_about_what_it_leaves_out() -> None:
    long = approval_question(approval({"body": "word " * 100}))
    assert len(long) < 200 and "and more, which is in the app" in long
    link = approval_question(approval({"url": "https://example.com/a?q=secret"}))
    assert "a link to example.com" in link and "secret" not in link
    assert "and more, which is in the app" in link


@pytest.mark.parametrize(
    ("error", "says"),
    [
        (unreachable_error("http://127.0.0.1:11434").to_api(), "Start Ollama"),
        (unreachable_error(None).to_api(), "cloud model"),
        (
            ApiError(code="unavailable", message="m", details={"reason": "model_missing"}),
            "isn't installed",
        ),
        (ApiError(code="unavailable", message="m", details=None), "isn't available"),
        (ApiError(code="timeout", message="m", details=None), "too long"),
        (ApiError(code="internal", message="m", details=None), "in the app"),
        (None, "didn't work"),
    ],
)
def test_a_failure_is_explained_in_words(error: ApiError | None, says: str) -> None:
    line = failure_line(error)
    assert says in line
    assert not any(sign in line for sign in ("http", "`", "127.0.0.1"))
