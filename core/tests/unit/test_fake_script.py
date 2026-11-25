"""``SANTRO_FAKE_SCRIPT``: the scripted offline model behind ``scripts/e2e_smoke.py --fake``."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from santro.brain.fake_llm import FakeScript, FakeTurn, ScriptedFakeLLM
from santro.brain.llm import Completion

TOOLS = [{"type": "function", "function": {"name": "fs__write", "parameters": {}}}]


def script(tmp_path: Path) -> FakeScript:
    path = tmp_path / "script.json"
    path.write_text(
        json.dumps(
            {
                "rules": [
                    {
                        "when": "write the file",
                        "tool_calls": [["fs.write", {"path": "a.txt"}]],
                        "text": "Saved.",
                    },
                    {"when": "slow", "text": "Finally.", "delay_s": 0.01},
                    {"when": "look it up", "route": "cloud", "text": "Cloud answer."},
                ]
            }
        ),
        encoding="utf-8",
    )
    return FakeScript.load(path)


async def complete(
    llm: ScriptedFakeLLM,
    messages: list[dict[str, str]],
    *,
    role: str = "main",
    tools: list[dict[str, object]] | None = None,
) -> Completion:
    final: Completion | None = None
    async for event in llm.stream(
        messages,
        role=role,
        tools=tools,
        json_mode=False,
        model="fake",  # type: ignore[arg-type]
    ):
        if isinstance(event, Completion):
            final = event
    assert final is not None
    return final


async def test_tool_rule_calls_then_answers(tmp_path: Path) -> None:
    llm = ScriptedFakeLLM(script(tmp_path))
    ask = [{"role": "user", "content": "Please WRITE THE FILE now"}]
    first = await complete(llm, ask, tools=TOOLS)
    assert [(c.name, json.loads(c.arguments)) for c in first.tool_calls] == [
        ("fs__write", {"path": "a.txt"})
    ]
    after = [*ask, {"role": "assistant", "content": ""}, {"role": "tool", "content": "ok"}]
    assert (await complete(llm, after, tools=TOOLS)).content == "Saved."
    # Without tools on offer (e.g. chitchat), the rule just answers.
    assert (await complete(llm, ask)).content == "Saved."


async def test_router_and_fallbacks(tmp_path: Path) -> None:
    llm = ScriptedFakeLLM(script(tmp_path))
    router = await complete(llm, [{"role": "user", "content": "write the file"}], role="router")
    assert json.loads(router.content) == {"route": "agent"}
    cloud = await complete(llm, [{"role": "user", "content": "look it up"}], role="router")
    assert json.loads(cloud.content) == {"route": "cloud"}
    chat = await complete(llm, [{"role": "user", "content": "slow please"}], role="router")
    assert json.loads(chat.content) == {"route": "chitchat"}
    echo = await complete(llm, [{"role": "user", "content": "unscripted"}])
    assert echo.content == "You said: unscripted"
    llm.push(FakeTurn(text="queued wins"))
    assert (await complete(llm, [{"role": "user", "content": "slow"}])).content == "queued wins"


def test_script_is_validated(tmp_path: Path) -> None:
    path = tmp_path / "bad.json"
    path.write_text('{"rules": [{"when": "", "text": "x"}]}', encoding="utf-8")
    with pytest.raises(ValidationError):
        FakeScript.load(path)
