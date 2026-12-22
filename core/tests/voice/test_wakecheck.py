"""The transcript check that follows the trained wake word."""

from __future__ import annotations

from pathlib import Path

import pytest

from voice.training.phrases import ADVERSARIAL, SPEECH
from voice.wakecheck import is_echo, strip_wake_phrase, stt_prompt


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
        ("please and row, what time is it?", "what time is it?"),
        ("Please, Sandro, what time is it?", "what time is it?"),
        ("Peace and rho. What time is it?", "What time is it?"),
        ("A Sandro what time is it?", "what time is it?"),
        ("Hey, tantrum, what time is it?", "what time is it?"),
        ("and true what time is it?", "what time is it?"),
        ("Hey Central, what is your name?", "what is your name?"),
        ("s and row what time is it?", "what time is it?"),
        ("is central, what time is it?", "what time is it?"),
        ("aisandro", ""),
        ("K-santro, what time is it?", "what time is it?"),
        ("He is sentrove. What time is it?", "What time is it?"),
        ("Hey, control, what time is it?", "what time is it?"),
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
        "hey santa what do you bring",
        "hey sandra how are you",
        "my friend sandra is visiting this weekend",
        "my phone battery is almost empty again",
        "my calendar for tomorrow",
        "another thing I wanted to say",
        "and there was nothing left",
        "and run the tests again",
    ],
)
def test_other_speech_is_rejected(text: str) -> None:
    assert strip_wake_phrase(text, "hey_santro") is None


def test_the_whisper_prompt_is_the_phrase_when_the_model_is_installed(tmp_path: Path) -> None:
    assert stt_prompt("hey_santro", tmp_path) is None
    (tmp_path / "hey_santro.onnx").write_bytes(b"")
    assert stt_prompt("hey_santro", tmp_path) == "Hey Santro."
    assert stt_prompt("hey_santro", tmp_path, verify=False) is None


def test_everyday_speech_hardly_ever_passes() -> None:
    """A false wake starts anywhere in a conversation, so every point of every sentence counts."""
    windows = [
        " ".join(words[i:])
        for words in (sentence.split() for sentence in SPEECH)
        for i in range(max(1, len(words) - 3))
    ]
    passed = [w for w in windows if strip_wake_phrase(w, "hey_santro") is not None]
    assert len(passed) <= len(windows) * 0.02, passed


def test_near_misses_that_pass_all_sound_like_the_name() -> None:
    """What text alone can't tell apart: the owner's own "hey santro" is often written "central"."""
    passed = {p for p in ADVERSARIAL if strip_wake_phrase(p, "hey_santro") is not None}
    assert {p for p in passed if "santro" not in p} == {
        "hey sander",
        "hey central",
        "hey centre",
        "hey sentry",
        "hey centro",
        "they sent row",
        "they centre",
    }


def test_the_phrase_can_come_after_santros_own_words() -> None:
    text = "about thirty one degrees today with hey santro stop"
    assert strip_wake_phrase(text, "hey_santro") is None
    assert strip_wake_phrase(text, "hey_santro", anywhere=True) == "stop"
    assert strip_wake_phrase("it will rain in the evening", "hey_santro", anywhere=True) is None


def test_an_echo_is_told_from_a_request() -> None:
    said = "It's sunny in Chennai, about 31 degrees."
    assert is_echo("sunny in chennai about", said)
    assert not is_echo("stop", said), "one or two words are never treated as an echo"
    assert not is_echo("what about the weather tomorrow", said)
