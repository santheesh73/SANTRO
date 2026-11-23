"""In-process test tools (the old P2 ``echo`` dev tool lives on here, for tests only)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from santro.tools.local import LocalTools
from santro.tools.types import ToolResult


class EchoArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str = Field(description="The text to echo back.", min_length=1, max_length=2000)


async def _echo(args: BaseModel) -> ToolResult:
    assert isinstance(args, EchoArgs)
    return ToolResult(content=args.text, summary=f"Echoed {len(args.text)} characters")


def echo_tools() -> LocalTools:
    tools = LocalTools()
    tools.register(
        "echo.say",
        description="Echo the given text back. Use only to test that tools work.",
        tier="read",
        model=EchoArgs,
        fn=_echo,
    )
    return tools
