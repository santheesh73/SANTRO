"""``python -m santro`` / ``santro`` command-line entry point.

``santro`` (no command) and ``santro serve`` run the core daemon on ``127.0.0.1:7777``.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from collections.abc import Sequence
from pathlib import Path

from santro import __version__
from santro.api.schemas import CONTRACT_VERSION
from santro.config import CoreEnv, SettingsError, SettingsStore, get_paths
from santro.config.token import ensure_token
from santro.observability import configure_logging
from santro.observability.console import utf8_stdio
from santro.storage import open_database

HOST = "127.0.0.1"
DEFAULT_PORT = 7777
GRACEFUL_SHUTDOWN_S = 5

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
    # Open WebSockets get GRACEFUL_SHUTDOWN_S to close before uvicorn cancels them; then the
    # lifespan stops every subsystem (each bounded, see santro.app.stop_within).
    uvicorn.run(
        create_app(),
        host=HOST,
        port=port,
        log_config=None,
        access_log=False,
        timeout_graceful_shutdown=GRACEFUL_SHUTDOWN_S,
    )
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
    doctor = sub.add_parser(
        "doctor", help="check Ollama, models, microphone, keyring, port and database"
    )
    doctor.add_argument("--json", action="store_true", help="machine-readable output")
    auth = sub.add_parser("auth", help="connect GitHub or Google (secrets go to the OS keyring)")
    auth_sub = auth.add_subparsers(dest="auth_command", required=True)
    gh = auth_sub.add_parser("github", help="store a GitHub personal access token")
    gh.add_argument(
        "--token-stdin", action="store_true", help="read the token from stdin instead of a prompt"
    )
    google = auth_sub.add_parser("google", help="sign in to Google (Gmail + Calendar)")
    google.add_argument(
        "--client-secrets",
        type=Path,
        help="the Desktop-app OAuth client JSON from Google Cloud Console (first time only)",
    )
    auth_sub.add_parser("status", help="check the stored connections (read-only calls)")
    out = auth_sub.add_parser("logout", help="remove a connection from the keyring")
    out.add_argument("service", choices=["github", "google"])
    return parser


def _auth(args: argparse.Namespace) -> int:
    from santro.tools.integrations import auth

    io = auth.AuthIO()
    if args.auth_command == "github":
        token = sys.stdin.readline() if args.token_stdin else None
        return asyncio.run(auth.github_login(io, token))
    if args.auth_command == "google":
        return asyncio.run(auth.google_login(io, args.client_secrets))
    if args.auth_command == "status":
        return asyncio.run(auth.status(io))
    return asyncio.run(auth.logout(io, args.service))


def main(argv: Sequence[str] | None = None) -> int:
    utf8_stdio()
    args = build_parser().parse_args(argv)
    env = CoreEnv()
    if args.command == "init":
        return asyncio.run(_init(env))
    if args.command == "paths":
        return _paths(env)
    if args.command == "auth":
        return _auth(args)
    if args.command == "doctor":
        from santro.observability import doctor

        return doctor.main(get_paths(env.home), env, as_json=args.json)
    return _serve(getattr(args, "port", DEFAULT_PORT))


if __name__ == "__main__":
    raise SystemExit(main())
