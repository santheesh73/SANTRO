"""Reply tokens → sentences for TTS (``santro.voice_bridge.sentences``)."""

from __future__ import annotations

import pytest

from santro.voice_bridge.sentences import CODE_PLACEHOLDER, SentenceSplitter, speakable


def split(text: str, step: int = 3) -> list[str]:
    splitter = SentenceSplitter()
    out: list[str] = []
    for i in range(0, len(text), step):
        out += splitter.feed(text[i : i + step])
    return out + splitter.flush()


@pytest.mark.parametrize("step", [1, 3, 17, 1000])
def test_streaming_is_chunk_independent(step: int) -> None:
    text = "Hi Santheesh! The build passed. Want the details?"
    assert split(text, step) == ["Hi Santheesh!", "The build passed.", "Want the details?"]


def test_sentence_is_released_as_soon_as_it_ends() -> None:
    splitter = SentenceSplitter()
    assert splitter.feed("It is sunny") == []
    assert splitter.feed(".") == [], "could still be 'sunny.com' or '3.5'"
    assert splitter.feed(" It") == ["It is sunny."]
    assert splitter.feed(" will rain") == []
    assert splitter.flush() == ["It will rain"]


def test_abbreviations_and_numbers_do_not_split() -> None:
    assert split("Dr. Rao met Mr. Kumar at 3.30 p.m. today. Ok.") == [
        "Dr. Rao met Mr. Kumar at 3.30 p.m. today.",
        "Ok.",
    ]
    assert split("Version 2.5.1 is out. Upgrade?") == ["Version 2.5.1 is out.", "Upgrade?"]


def test_lists_and_markdown_become_prose() -> None:
    text = "Today:\n- **standup** at 10\n- review [PR 4](https://github.com/x/y/pull/4)\n"
    assert split(text) == ["Today:", "standup at 10", "review PR 4"]


def test_code_blocks_are_not_read_aloud() -> None:
    text = "Here you go: ```python\nprint('hi')\n```\nRun it with uv."
    assert split(text) == ["Here you go:", CODE_PLACEHOLDER, "Run it with uv."]
    assert split("```js\nconsole.log(1)") == [CODE_PLACEHOLDER], "unterminated block at the end"


def test_long_run_on_is_cut_for_latency() -> None:
    clause = "and then we checked the logs, the metrics, the traces"
    out = split(" ".join([clause] * 8))
    assert len(out) > 1 and all(len(s) <= 230 for s in out)


def test_speakable() -> None:
    assert speakable("See https://santro.dev/docs now") == "See a link now"
    assert speakable("## Plan\n1. *ship* `P7`") == "Plan ship P7"
    assert speakable("   ") == ""
