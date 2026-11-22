"""The set of tools the core knows about, with per-tool enable toggles (``/tools``).

Tool *definitions* are registered by the MCP registry (P4, :mod:`santro.tools.registry`);
the user's enabled/disabled choice is persisted in ``tool_state`` and survives restarts.
"""

from __future__ import annotations

from santro.api.errors import not_found
from santro.api.schemas import Tool, utcnow
from santro.storage import Database
from santro.storage.models import ToolStateRow


class ToolCatalog:
    def __init__(self, db: Database) -> None:
        self._db = db
        self._tools: dict[str, Tool] = {}

    async def register(self, tool: Tool) -> Tool:
        """Add or replace a tool definition, applying any stored toggle."""
        async with self._db.session() as s:
            state = await s.get(ToolStateRow, tool.name)
        if state is not None:
            tool = tool.model_copy(update={"enabled": state.enabled})
        self._tools[tool.name] = tool
        return tool

    def unregister_server(self, server: str) -> None:
        for name in [n for n, t in self._tools.items() if t.server == server]:
            del self._tools[name]

    def list(self) -> list[Tool]:
        return sorted(self._tools.values(), key=lambda t: t.name)

    def get(self, name: str) -> Tool:
        tool = self._tools.get(name)
        if tool is None:
            raise not_found("Tool", name)
        return tool

    def is_enabled(self, name: str) -> bool:
        tool = self._tools.get(name)
        return tool is not None and tool.enabled

    async def set_enabled(self, name: str, enabled: bool) -> Tool:
        tool = self.get(name).model_copy(update={"enabled": enabled})
        async with self._db.session() as s:
            state = await s.get(ToolStateRow, name)
            if state is None:
                state = ToolStateRow(name=name, enabled=enabled)
            state.enabled = enabled
            state.updated_at = utcnow()
            s.add(state)
        self._tools[name] = tool
        return tool
