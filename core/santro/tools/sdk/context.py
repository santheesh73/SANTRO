"""``ToolContext``: what a tool function receives as its first argument (contract §6)."""

from __future__ import annotations

from pathlib import Path

import httpx
import structlog

from santro.api.schemas import Settings
from santro.config.paths import SantroPaths, get_paths
from santro.config.settings import SettingsStore

HTTP_TIMEOUT_S = 30.0


class ToolContext:
    """Per-process context shared by every call of a tool server.

    * ``settings`` — the user's current settings (read-only; re-read when ``santro.toml`` changes)
    * ``home`` — ``SANTRO_HOME``
    * ``log`` — structlog logger (never prints to stdout, which carries the MCP protocol)
    * ``http`` — shared ``httpx.AsyncClient`` (30 s timeout)
    """

    def __init__(
        self,
        server: str,
        *,
        home: Path | None = None,
        settings: Settings | None = None,
    ) -> None:
        self.server = server
        self._paths: SantroPaths = get_paths(home)
        self._fixed_settings = settings
        self._store: SettingsStore | None = None
        self._mtime: float | None = None
        self._http: httpx.AsyncClient | None = None
        self.log = structlog.get_logger(f"santro.tools.{server}")

    @property
    def home(self) -> Path:
        return self._paths.home

    @property
    def settings(self) -> Settings:
        if self._fixed_settings is not None:
            return self._fixed_settings
        try:
            mtime: float | None = self._paths.config_file.stat().st_mtime
        except FileNotFoundError:
            mtime = None
        if self._store is None or mtime != self._mtime:
            self._store = SettingsStore(self._paths)
            self._store.load()
            self._mtime = mtime
        return self._store.settings.model_copy(deep=True)

    @property
    def http(self) -> httpx.AsyncClient:
        if self._http is None:
            self._http = httpx.AsyncClient(timeout=HTTP_TIMEOUT_S, follow_redirects=True)
        return self._http

    async def aclose(self) -> None:
        if self._http is not None:
            await self._http.aclose()
            self._http = None
