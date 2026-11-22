"""``python -m santro`` / ``santro`` command-line entry point.

``santro`` (no command) and ``santro serve`` run the core daemon on ``127.0.0.1:7777``.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from collections.abc import Sequence

from santro import __version__
from santro.api.schemas import CONTRACT_VERSION
from santro.config import CoreEnv, SettingsError, SettingsStore, get_paths
from santro.config.token import ensure_token
from santro.observability import configure_logging
from santro.storage import open_database

HOST = "127.0.0.1"
DEFAULT_PORT = 7777

STARTER_TOML = """\
# Santro user settings. Every key is optional; see santro.example.toml in the repository for
# the full, documented list. PATCH /api/v1/settings (the app's Settings screen) edits this file.

[user]
name = "Santheesh"
timezone = "UTC"
"""


async def _init(env: CoreEnv) -> int:
    paths = get_paths(env.home).ensure()
    configure_logging(paths.logs, level=env.log_level, console=False)
    if not paths.config_file.exists():
        paths.config_file.write_text(STARTER_TOML, encoding="utf-8")
    ensure_token(paths.auth_token)
    try:
        settings = SettingsStore(paths).load()
    except SettingsError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    db = await open_database(paths.db)
    await db.close()
    print(f"Santro home : {paths.home}")
    print(f"Config      : {paths.config_file}")
    print(f"Database    : {paths.db} (migrated)")
    print(f"Auth token  : {paths.auth_token}")
    print(f"Profile     : {settings.profile} → main model {settings.models.main}")
    return 0


def _serve(port: int) -> int:
    import uvicorn

    from santro.app import create_app

    # Contract §0: loopback only. uvicorn picks uvloop automatically where it is installed.
    uvicorn.run(create_app(), host=HOST, port=port, log_config=None, access_log=False)
    return 0


def _paths(env: CoreEnv) -> int:
    paths = get_paths(env.home)
    for name in (
        "home",
        "config_file",
        "auth_token",
        "db",
        "lancedb",
        "notes",
        "benchmark",
        "wakeword",
        "logs",
    ):
        print(f"{name:12}{getattr(paths, name)}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="santro", description="Santro Core")
    parser.add_argument(
        "--version", action="version", version=f"santro {__version__} (contract {CONTRACT_VERSION})"
    )
    sub = parser.add_subparsers(dest="command")
    serve = sub.add_parser("serve", help="run the core daemon (default)")
    serve.add_argument("--port", type=int, default=DEFAULT_PORT, help=argparse.SUPPRESS)
    sub.add_parser("init", help="create SANTRO_HOME, config, auth token and database")
    sub.add_parser("paths", help="print the files and folders Santro uses")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    env = CoreEnv()
    if args.command == "init":
        return asyncio.run(_init(env))
    if args.command == "paths":
        return _paths(env)
    return _serve(getattr(args, "port", DEFAULT_PORT))


if __name__ == "__main__":
    raise SystemExit(main())
