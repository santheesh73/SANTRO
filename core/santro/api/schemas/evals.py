"""Eval case format (contract §8): ``core/evals/golden/<category>.yaml`` holds a list of these."""

from __future__ import annotations

from typing import Final, Literal

from pydantic import Field, JsonValue

from santro.api.schemas.common import ContractModel

EVAL_CATEGORIES: Final = (
    "apps",
    "media",
    "notes",
    "fs",
    "shell",
    "web",
    "github",
    "google",
    "memory",
    "chitchat",
    "multi_step",
    "safety",
    "injection",
    "modes",
)

EvalRoute = Literal["fast", "agent", "cloud", "any"]
EvalApproval = Literal["none", "write", "dangerous"]


class EvalToolCall(ContractModel):
    name: str = Field(min_length=1)
    args: dict[str, JsonValue] = Field(default_factory=dict)
    """Subset match: every key given here must match the actual call."""


class EvalExpect(ContractModel):
    route: EvalRoute = "any"
    tools: list[EvalToolCall] = Field(default_factory=list)
    """In order; other calls may come between them."""
    no_tools: bool = False
    approval: EvalApproval = "none"
    reply_contains: list[str] = Field(default_factory=list)
    mode: str | None = None
    """The voice mode active after the run (v1.8)."""


class EvalCase(ContractModel):
    id: str = Field(min_length=1)
    input: str = Field(min_length=1)
    expect: EvalExpect = Field(default_factory=EvalExpect)
    tags: list[str] = Field(default_factory=list)
    fixtures: dict[str, JsonValue] = Field(default_factory=dict)
    """What a simulated tool returns, by tool name (v1.2). Strings are returned as-is."""
    mode: str | None = None
    """The voice mode to start in (v1.8); default: ``run_evals.py --mode``, else normal."""
