"""The transcript check that follows the trained wake word."""

from __future__ import annotations

from pathlib import Path

import pytest

from voice.wakecheck import strip_wake_phrase, stt_prompt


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
        ("Hey, tan true, what time is it?", "what time is it?"),  # heard on a real PC
        ("Hey and row, what time is it", "what time is it"),
        # Whisper base on a real PC, which keeps the consonants but not the spelling:
        ("Hey Sandrobe, what time is it?", "what time is it?"),
        ("Please untrub, what time is it?", "what time is it?"),
        ("this and row what time is it?", "what time is it?"),
        ("Is Andrew what time is it?", "what time is it?"),
        ("in the center what time is it?", "what time is it?"),
        ("central what time is it?", "what time is it?"),
        ("and draw what time is it?", "what time is it?"),
        ("Next intro, what time is it?", "what time is it?"),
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
        "hey can do what you said",
        "that is very interesting to me",
        "he went to the country side",
        "turn on the lights please",
        "so the next thing is to enter the code",
        "yes that is true",
        "one two three four",
        "tell me a story",
        "10%",
    ],
)
def test_other_speech_is_rejected(text: str) -> None:
    assert strip_wake_phrase(text, "hey_santro") is None


def test_the_whisper_prompt_is_the_phrase_when_the_model_is_installed(tmp_path: Path) -> None:
    assert stt_prompt("hey_santro", tmp_path) is None
    (tmp_path / "hey_santro.onnx").write_bytes(b"")
    assert stt_prompt("hey_santro", tmp_path) == "Hey Santro."
    assert stt_prompt("hey_santro", tmp_path, verify=False) is None
