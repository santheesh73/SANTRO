"""``python -m santro`` / ``santro`` command-line entry point.

``santro`` (no command) and ``santro serve`` run the core daemon on ``127.0.0.1:7777``.
"""

from __future__ import annotations

import asyncio
import contextlib
import getpass
import json
import sys
from collections.abc import Sequence
from enum import StrEnum
from pathlib import Path
from typing import Annotated

import typer

from santro import __version__
from santro.api.schemas import CONTRACT_VERSION
from santro.api.schemas.models import UserSettings
from santro.config import CoreEnv, SettingsError, SettingsStore, get_paths
from santro.config.token import ensure_token
from santro.observability import configure_logging
from santro.observability.console import utf8_stdio
from santro.service import Entry
from santro.storage import open_database

HOST = "127.0.0.1"
DEFAULT_PORT = 7777
GRACEFUL_SHUTDOWN_S = 5

STARTER_TOML = """\
# Santro user settings. Every key is optional; see santro.example.toml in the repository for
# the full, documented list. PATCH /api/v1/settings (the app's Settings screen) edits this file.

[user]
name = {name}
timezone = "{timezone}"
"""


def account_name() -> str:
    """The name of this PC's account, as what Santro calls its owner until they change it."""
    try:
        name = getpass.getuser().strip()
    except (OSError, KeyError, ImportError):
        name = ""
    if not name or name.lower() in ("root", "user", "admin", "administrator"):
        return UserSettings().name
    return name.title() if name.isupper() or name.islower() else name


def local_timezone() -> str:
    """This PC's IANA time zone (e.g. ``Asia/Kolkata``; Windows names are mapped), or UTC."""
    from zoneinfo import ZoneInfo

    try:
        import tzlocal

        name = tzlocal.get_localzone_name()
        if name:
            ZoneInfo(name)  # make sure Python knows it
            return name.removeprefix("Etc/") if name in ("Etc/UTC", "Etc/GMT") else name
    except Exception:  # noqa: S110 - any failure falls back to UTC
        pass
    return "UTC"


async def _init(env: CoreEnv) -> int:
    paths = get_paths(env.home).ensure()
    configure_logging(paths.logs, level=env.log_level, console=False)
    if not paths.config_file.exists():
        paths.config_file.write_text(
            STARTER_TOML.format(
                name=json.dumps(account_name(), ensure_ascii=False), timezone=local_timezone()
            ),
            encoding="utf-8",
        )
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


def _who_has(port: int) -> tuple[bool, str]:
    """Whether the program on Santro's port is Santro (it may still be starting), and a message."""
    from santro import service

    if service.is_running(port, timeout=service.STARTUP_S):
        return True, f"Santro is already running on {HOST}:{port}."
    return False, (
        f"error: another program uses {HOST}:{port}. Close it and try again "
        "(`santro doctor` checks the port)."
    )


def _serve(port: int) -> int:
    import uvicorn

    from santro import service
    from santro.app import create_app

    try:
        sock = service.claim_port(port)  # before anything else: see claim_port
    except OSError:
        print(_who_has(port)[1], file=sys.stderr)
        return 1
    # Contract §0: loopback only. uvicorn picks uvloop automatically where it is installed.
    # Open WebSockets get GRACEFUL_SHUTDOWN_S to close before uvicorn cancels them; then the
    # lifespan stops every subsystem (each bounded, see santro.app.stop_within).
    server = uvicorn.Server(
        uvicorn.Config(
            create_app(),
            host=HOST,
            port=port,
            log_config=None,
            access_log=False,
            timeout_graceful_shutdown=GRACEFUL_SHUTDOWN_S,
        )
    )
    with sock, contextlib.suppress(KeyboardInterrupt):
        server.run(sockets=[sock])
    return 0 if server.started else 3  # uvicorn's own exit code for a failed startup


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


def register_core_commands(app: typer.Typer) -> None:
    """Add the core-track commands to the ``santro`` Typer app (``santro.interfaces.cli``)."""

    def done(code: int) -> None:
        if code:
            raise typer.Exit(code)

    @app.command()
    def serve(port: Annotated[int, typer.Option(hidden=True)] = DEFAULT_PORT) -> None:
        """Run the core daemon (the default when no command is given)."""
        done(_serve(port))

    @app.command()
    def init() -> None:
        """Create SANTRO_HOME, config, auth token and database."""
        done(asyncio.run(_init(CoreEnv())))

    @app.command()
    def paths() -> None:
        """Print the files and folders Santro uses."""
        done(_paths(CoreEnv()))

    @app.command()
    def doctor(
        as_json: Annotated[bool, typer.Option("--json", help="machine-readable output")] = False,
    ) -> None:
        """Check Ollama, models, microphone, keyring, port and database."""
        from santro.observability import doctor as checks

        env = CoreEnv()
        done(checks.main(get_paths(env.home), env, as_json=as_json))

    @app.command()
    def start() -> None:
        """Start the core in the background (no terminal window needed)."""
        from santro import service

        if service.port_taken(DEFAULT_PORT):
            ours, message = _who_has(DEFAULT_PORT)
            print(message, file=sys.stdout if ours else sys.stderr)
            raise typer.Exit(0 if ours else 1)
        print("Starting Santro…", flush=True)
        command = service.launch_command(service.current_platform())
        if service.start_detached(command, DEFAULT_PORT):
            print(f"Santro is running on {HOST}:{DEFAULT_PORT}.")
            return
        print("error: Santro did not start. Run `santro serve` to see why.", file=sys.stderr)
        raise typer.Exit(1)

    svc = typer.Typer(help="Start Santro automatically when you log in.", no_args_is_help=True)
    app.add_typer(svc, name="service")

    def autostart_entry() -> Entry:
        from santro import service

        platform = service.current_platform()
        return service.entry(platform, service.launch_command(platform), Path.home())

    @svc.command("install")
    def service_install() -> None:
        """Run Santro in the background at every login."""
        from santro import service

        print(f"Santro will start at login ({service.install(autostart_entry())}).")

    @svc.command("uninstall")
    def service_uninstall() -> None:
        """Stop starting Santro at login."""
        from santro import service

        removed = service.uninstall(autostart_entry())
        print("Removed." if removed else "Santro was not set to start at login.")

    @svc.command("status")
    def service_status() -> None:
        """Say whether it starts at login and whether it is running now."""
        from santro import service

        item = autostart_entry()
        print(f"Starts at login : {'yes' if service.installed(item) else 'no'} ({item.path})")
        print(f"Running now     : {'yes' if service.is_running(DEFAULT_PORT) else 'no'}")

    auth = typer.Typer(
        help="Connect GitHub or Google (secrets go to the OS keyring).", no_args_is_help=True
    )
    app.add_typer(auth, name="auth")

    @auth.command("github")
    def auth_github(
        token_stdin: Annotated[
            bool, typer.Option("--token-stdin", help="read the token from stdin, not a prompt")
        ] = False,
    ) -> None:
        """Store a GitHub personal access token."""
        from santro.tools.integrations import auth as flows

        token = sys.stdin.readline() if token_stdin else None
        done(asyncio.run(flows.github_login(flows.AuthIO(), token)))

    @auth.command("google")
    def auth_google(
        client_secrets: Annotated[
            Path | None,
            typer.Option(help="the Desktop-app OAuth client JSON (first time only)"),
        ] = None,
    ) -> None:
        """Sign in to Google (Gmail + Calendar)."""
        from santro.tools.integrations import auth as flows

        done(asyncio.run(flows.google_login(flows.AuthIO(), client_secrets)))

    @auth.command("telegram")
    def auth_telegram(
        token_stdin: Annotated[
            bool, typer.Option("--token-stdin", help="read the token from stdin, not a prompt")
        ] = False,
    ) -> None:
        """Store the Telegram bot token from @BotFather."""
        from santro.interfaces import telegram_bot

        done(telegram_bot.store_token(sys.stdin.readline() if token_stdin else None))

    @auth.command("status")
    def auth_status() -> None:
        """Check the stored connections (read-only calls)."""
        from santro.tools.integrations import auth as flows

        done(asyncio.run(flows.status(flows.AuthIO())))

    @auth.command("logout")
    def auth_logout(service: Annotated[Service, typer.Argument()]) -> None:
        """Remove a connection from the keyring."""
        from santro.tools.integrations import auth as flows

        done(asyncio.run(flows.logout(flows.AuthIO(), service.value)))


class Service(StrEnum):
    github = "github"
    google = "google"


def build_app() -> typer.Typer:
    from santro.interfaces import cli

    def default() -> None:
        if code := _serve(DEFAULT_PORT):
            raise typer.Exit(code)

    app = cli.build_app(
        default=default, version=f"santro {__version__} (contract {CONTRACT_VERSION})"
    )
    register_core_commands(app)
    cli.register_bot_command(app)
    return app


def main(argv: Sequence[str] | None = None) -> int:
    utf8_stdio()
    app = build_app()
    try:
        result = app(args=list(argv) if argv is not None else None, standalone_mode=False)
    except typer.Abort:
        return 1
    except typer.TyperException as exc:  # usage errors (unknown command, bad option…)
        show = getattr(exc, "show", None)
        if callable(show):
            show()
        return int(getattr(exc, "exit_code", 2))
    return result if isinstance(result, int) else 0


if __name__ == "__main__":
    raise SystemExit(main())
