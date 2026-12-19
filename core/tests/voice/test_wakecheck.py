"""The transcript check that follows the trained wake word."""

from __future__ import annotations

import pytest

from voice.wakecheck import strip_wake_phrase


@pytest.mark.parametrize(
    ("text", "command"),
    [
        ("Hey Santro, what time is it?", "what time is it?"),
        ("hey santro what's the weather", "what's the weather"),
        ("Hey Sandro, open notes", "open notes"),
        ("hey centro play music", "play music"),
        ("Hey, Santro. Stop", "Stop"),
        ("heysantro what time is it", "what time is it"),
        ("uh hey santro lights off", "lights off"),
        ("Hey Santro", ""),
        ("hey santro.", ""),
        ("Santro what time is it", "what time is it"),
    ],
)
def test_the_phrase_is_found_and_removed(text: str, command: str) -> None:
    assert strip_wake_phrase(text, "hey_santro") == command


@pytest.mark.parametrize(
    "text",
    [
        "what is the weather in chennai today",
        "hey what is the weather",
        "I was telling him about the plan for tomorrow",
        "the cat sat on the mat and then it left",
        "",
        "thanks everybody see you next week",
    ],
)
def test_other_speech_is_rejected(text: str) -> None:
    assert strip_wake_phrase(text, "hey_santro") is None
