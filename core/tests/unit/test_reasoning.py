"""Reasoning from models that think even with thinking off never reaches the reply (D161)."""

from __future__ import annotations

import pytest

from santro.api.schemas import Settings
from santro.brain.fake_llm import FakeLLM, FakeTurn
from santro.brain.llm import Completion, LLMClient, TextDelta
from santro.brain.reasoning import ReasoningFilter, may_think

THOUGHT = "We are asked about caches. Two sentences, keep it short."
ANSWER = "A CPU cache is fast memory near the core. It saves trips to RAM."


def run(chunks: list[str], *, hold: bool) -> tuple[list[str], bool]:
    reasoning = ReasoningFilter(hold=hold)
    out = [reasoning.feed(c) for c in chunks]
    out.append(reasoning.finish())
    return [o for o in out if o], reasoning.saw_reasoning


def test_qwen_thinking_2507_style_is_cut_at_the_close_tag() -> None:
    """The template opens <think> itself: the stream is reasoning, </think>, then the answer."""
    chunks = [THOUGHT[:20], THOUGHT[20:], "\n</thi", "nk>\n\n", ANSWER[:10], ANSWER[10:]]
    shown, saw = run(chunks, hold=True)
    assert "".join(shown) == ANSWER and saw


def test_explicit_think_block_is_dropped_even_when_not_holding() -> None:
    shown, saw = run(["  <thi", "nk>", THOUGHT, "</think>", ANSWER], hold=False)
    assert "".join(shown) == ANSWER and saw


def test_direct_answers_stream_or_are_released_at_the_end() -> None:
    passing, saw = run([ANSWER[:5], ANSWER[5:]], hold=False)
    assert passing == [ANSWER[:5], ANSWER[5:]] and not saw  # streamed as it came
    held, saw = run([ANSWER[:5], ANSWER[5:]], hold=True)
    assert held == [ANSWER] and not saw  # held, then released whole


def test_running_out_while_thinking_shows_nothing() -> None:
    shown, saw = run(["<think>", THOUGHT], hold=False)
    assert shown == [] and saw


async def collect(llm: LLMClient) -> tuple[list[str], Completion]:
    texts: list[str] = []
    final: Completion | None = None
    async for event in llm.stream([{"role": "user", "content": "cache?"}]):
        if isinstance(event, TextDelta):
            texts.append(event.text)
        else:
            final = event
    assert final is not None
    return texts, final


def test_which_models_may_think() -> None:
    for model in ("qwen3:4b", "qwen3:8b", "deepseek-r1:7b", "qwq", "gpt-oss:20b", "x-thinking"):
        assert may_think(model), model
    for model in ("qwen3:4b-instruct", "llama3.2:3b", "gemma3:4b", "gemini-2.5-flash", "fake"):
        assert not may_think(model), model


@pytest.mark.parametrize("thinks", [True, False])
async def test_client_learns_per_model(thinks: bool, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("santro.brain.llm.may_think", lambda _model: True)  # e.g. qwen3:4b
    fake = FakeLLM()
    reply = f"{THOUGHT} </think> {ANSWER}" if thinks else ANSWER
    fake.push(FakeTurn(text=reply))
    fake.push(FakeTurn(text=reply))
    llm = LLMClient(settings=lambda: Settings(), provider="fake", fake=fake)
    first, completion = await collect(llm)
    assert "".join(first) == ANSWER and completion.content == ANSWER
    second, completion = await collect(llm)
    assert "".join(second) == ANSWER and completion.content == ANSWER
    # An unknown direct model is held back once, then streams word by word. A thinking model
    # is held until </think>, and the answer after it streams.
    assert (len(first) == 1) is not thinks
    assert len(second) > 1


async def test_models_that_cannot_think_always_stream() -> None:
    fake = FakeLLM()
    fake.push(FakeTurn(text=ANSWER))
    llm = LLMClient(settings=lambda: Settings(), provider="fake", fake=fake)
    first, _ = await collect(llm)
    assert len(first) > 1
