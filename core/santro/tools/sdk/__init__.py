"""Santro tool server SDK (contract §6).

    from pydantic import BaseModel, Field
    from santro.tools.sdk import ToolServer, Tier, ToolError, ToolContext

    server = ToolServer("notes")

    @server.tool(tier=Tier.READ, description="Find notes, optionally filtered by a query.")
    async def find(ctx: ToolContext, query: str | None = None, limit: int = Field(20, le=100)):

    if __name__ == "__main__":
        server.run()

Each server is a standalone MCP stdio process. Tier, ``untrusted_output`` and the timeout travel
to the core in the tool's MCP ``_meta`` (key ``santro``); the core's Tool Gateway enforces them.
"""

from santro.tools.sdk.context import ToolContext
from santro.tools.sdk.errors import TOOL_ERROR_CODES, ToolError, ToolErrorCode
from santro.tools.sdk.server import (
    DEFAULT_TIMEOUT_S,
    META_KEY,
    TestingClient,
    Tier,
    ToolDefinition,
    ToolServer,
)

__all__ = [
    "DEFAULT_TIMEOUT_S",
    "META_KEY",
    "TOOL_ERROR_CODES",
    "TestingClient",
    "Tier",
    "ToolContext",
    "ToolDefinition",
    "ToolError",
    "ToolErrorCode",
    "ToolServer",
]
