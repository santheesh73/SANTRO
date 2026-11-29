"""The CLI and the bot are API clients (kickoff C7): they may use the contract models, settings
paths/secrets and each other, never the brain, memory, sessions, tools or storage."""

from __future__ import annotations

import ast
from pathlib import Path

import santro.interfaces

ALLOWED = ("santro.api.schemas", "santro.config", "santro.interfaces")


def test_interfaces_reach_the_core_only_through_the_api() -> None:
    package = Path(santro.interfaces.__file__).parent
    offenders: list[str] = []
    for path in sorted(package.glob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            names: list[str] = []
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                names = [node.module]
            for name in names:
                if name.startswith("santro") and not name.startswith(ALLOWED):
                    offenders.append(f"{path.name}: {name}")
    assert offenders == []
