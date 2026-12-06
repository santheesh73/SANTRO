"""``SANTRO_HOME`` layout (contract §0). No other module hard-codes a path."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

HOME_ENV = "SANTRO_HOME"
DEFAULT_HOME = "~/.santro"


def santro_home() -> Path:
    """Resolve ``SANTRO_HOME`` (env var, default ``~/.santro``) to an absolute path."""
    raw = os.environ.get(HOME_ENV) or DEFAULT_HOME
    return Path(raw).expanduser().resolve()


@dataclass(frozen=True, slots=True)
class SantroPaths:
    """Every file and directory Santro uses, relative to one home directory."""

    home: Path

    @property
    def config_file(self) -> Path:
        return self.home / "santro.toml"

    @property
    def auth_token(self) -> Path:
        return self.home / "auth_token"

    @property
    def db(self) -> Path:
        return self.home / "santro.db"

    @property
    def checkpoints(self) -> Path:
        """LangGraph agent checkpoints (separate file: no lock contention with ``santro.db``)."""
        return self.home / "checkpoints.db"

    @property
    def lancedb(self) -> Path:
        return self.home / "lancedb"

    @property
    def notes(self) -> Path:
        return self.home / "notes"

    @property
    def benchmark(self) -> Path:
        return self.home / "benchmark.json"

    @property
    def wakeword(self) -> Path:
        return self.home / "wakeword"

    @property
    def voice_models(self) -> Path:
        """Speech models fetched by ``python -m voice setup`` (whisper, wake word, TTS)."""
        return self.home / "models" / "voice"

    @property
    def logs(self) -> Path:
        return self.home / "logs"

    @property
    def backups(self) -> Path:
        return self.home / "backups"

    @property
    def trash(self) -> Path:
        return self.home / "trash"

    @property
    def browser(self) -> Path:
        return self.home / "browser"

    @property
    def modes(self) -> Path:
        """User overrides and custom voice modes (``<id>.toml``)."""
        return self.home / "modes"

    def directories(self) -> tuple[Path, ...]:
        return (
            self.home,
            self.lancedb,
            self.notes,
            self.wakeword,
            self.logs,
            self.backups,
            self.trash,
            self.browser,
        )

    def ensure(self) -> SantroPaths:
        """Create the home directory tree (idempotent). A new home is private to its owner on
        POSIX (``chmod 700``); on Windows it inherits the user profile's ACL. ``santro doctor``
        checks both (its ``privacy`` check)."""
        created = not self.home.exists()
        self.home.mkdir(parents=True, exist_ok=True)
        if created and os.name == "posix":
            self.home.chmod(0o700)
        for directory in self.directories():
            directory.mkdir(parents=True, exist_ok=True)
        return self


def get_paths(home: Path | None = None) -> SantroPaths:
    """Paths for ``home`` (default: :func:`santro_home`)."""
    return SantroPaths(home=(home or santro_home()).expanduser().resolve())
