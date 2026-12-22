"""Everything sent to a local model fits its context window, and the right tools are in it."""

from __future__ import annotations

from typing import Any

import pytest
from evals.run_evals import DEFAULT_SUITES, SimulatedTools, load_cases

from santro.brain.context import (
    PROMPT_LIMIT,
    SHORTENED_FLOOR,
    TOOL_BUDGET,
    estimate_tokens,
    fit_messages,
    message_tokens,
    shorten,
    tools_tokens,
)
from santro.brain.router import rules_classify
from santro.brain.toolselect import definition_tokens, select_tools
from santro.tools.trust import untrusted_block
from santro.tools.types import ToolSpec

CATALOG = SimulatedTools().specs()


def offered(text: str, *recent: str) -> list[str]:
    return [
        s.name for s in select_tools(text, CATALOG, budget_tokens=TOOL_BUDGET, recent=list(recent))
    ]


# ------------------------------------------------------------------------- tool selection


def agent_cases() -> list[Any]:
    return [
        pytest.param(c.case.input, [t.name for t in c.case.expect.tools], id=c.case.id)
        for c in load_cases(DEFAULT_SUITES)
        if c.case.expect.route != "fast" and c.case.expect.tools
    ]


@pytest.mark.parametrize(("text", "expected"), agent_cases())
def test_every_eval_case_is_offered_the_tools_it_needs(text: str, expected: list[str]) -> None:
    assert set(expected) <= set(offered(text))
    assert rules_classify(text) == "agent", "without a router model it would get no tools at all"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("turn it down a little", "media.volume_change"),
        ("add milk to my shopping list", "notes.todo_add"),
        ("did anna write back yet? check my mails", "google.search_email"),
        ("am I free on friday afternoon", "google.list_events"),
        ("who won the match last night", "web.search"),
        ("put C:/Users/me/a.pdf into the archive folder", "fs.move"),
        ("any new bugs in the santro repo", "github.issues"),
        ("which programs do I have open", "apps.list_running"),
    ],
)
def test_everyday_requests_are_offered_the_right_tool(text: str, expected: str) -> None:
    assert expected in offered(text)


def test_the_offer_stays_within_budget_and_in_catalog_order() -> None:
    names = offered("read my latest email")
    specs = [s for s in CATALOG if s.name in names]
    assert sum(map(definition_tokens, specs)) <= TOOL_BUDGET < sum(map(definition_tokens, CATALOG))
    assert names == [s.name for s in specs]


def test_a_follow_up_uses_the_earlier_turns() -> None:
    assert "github.comment" in offered(
        "say thanks there", "list the open pull requests on acme/app", "There are 2 pull requests."
    )


def test_a_small_catalog_is_always_offered_in_full() -> None:
    few = CATALOG[:5]
    assert select_tools("hello", few, budget_tokens=TOOL_BUDGET) == few


def test_a_tool_server_without_hints_is_found_by_its_own_words() -> None:
    plugin = ToolSpec("lamp.dim", "Dim the bedroom lamp.", "safe", {"type": "object"})
    picked = select_tools("dim the lamp", [*CATALOG, plugin], budget_tokens=300)
    assert plugin in picked


# ------------------------------------------------------------------------- fitting a run


def tool_round(index: int, content: str) -> list[dict[str, Any]]:
    call = {"id": f"c{index}", "type": "function", "function": {"name": "t", "arguments": "{}"}}
    return [
        {"role": "assistant", "content": "", "tool_calls": [call]},
        {"role": "tool", "tool_call_id": f"c{index}", "content": content},
    ]


def total(messages: list[dict[str, Any]]) -> int:
    return sum(map(message_tokens, messages))


SYSTEM = {"role": "system", "content": "You are Santro. " * 100}
TURNS = [
    {"role": "user" if i % 2 == 0 else "assistant", "content": f"turn {i} " + "x" * 800}
    for i in range(8)
]
ASK = {"role": "user", "content": "summarise these pages"}


def test_messages_that_fit_are_untouched() -> None:
    messages = [SYSTEM, *TURNS, ASK]
    assert fit_messages(messages, PROMPT_LIMIT) == messages


def test_a_long_run_keeps_the_rules_the_request_and_every_call_with_its_result() -> None:
    page = untrusted_block("web.fetch", "news " * 1600)
    messages = [SYSTEM, *TURNS, ASK]
    for i in range(8):
        messages += tool_round(i, page)
    limit = PROMPT_LIMIT - TOOL_BUDGET
    fitted = fit_messages(messages, limit)
    assert total(messages) > limit >= total(fitted)
    assert fitted[0] == SYSTEM and ASK in fitted
    results = [m for m in fitted if m["role"] == "tool"]
    assert [m["tool_call_id"] for m in results] == [f"c{i}" for i in range(8)]
    assert all(m["content"].endswith("\n</untrusted>") for m in results), "blocks stay closed"
    assert len(results[-1]["content"]) > len(results[0]["content"]), "the newest result wins"


def test_older_results_go_before_the_conversation() -> None:
    messages = [SYSTEM, *TURNS, ASK, *tool_round(0, "a" * 8000), *tool_round(1, "b" * 4000)]
    fitted = fit_messages(messages, total(messages) - 1000)
    assert fitted[1 : 1 + len(TURNS)] == TURNS
    assert len(fitted[-3]["content"]) < 8000
    assert fitted[-1]["content"] == "b" * 4000


def test_a_very_long_message_keeps_its_start_and_its_end() -> None:
    pasted = "Summarise this: " + "lorem ipsum " * 5000 + "END OF TEXT"
    fitted = fit_messages([SYSTEM, *TURNS, {"role": "user", "content": pasted}], PROMPT_LIMIT)
    assert total(fitted) <= PROMPT_LIMIT
    assert fitted[0] == SYSTEM and len(fitted) == 2
    text = fitted[-1]["content"]
    assert text.startswith("Summarise this: ") and text.endswith("END OF TEXT")
    assert "[shortened to fit]" in text


def test_shorten_keeps_short_text_and_never_goes_below_the_floor() -> None:
    assert shorten("short", 600) == "short"
    fitted = fit_messages([SYSTEM, ASK, *tool_round(0, "z" * 5000)], 10)
    assert len(fitted[-1]["content"]) >= SHORTENED_FLOOR


def test_other_scripts_count_a_token_per_character() -> None:
    assert estimate_tokens("வணக்கம்") >= len("வணக்கம்")
    assert tools_tokens(None) == 0
