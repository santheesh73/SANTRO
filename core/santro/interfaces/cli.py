"""The ``santro`` command line: talk to a running core over its API (contract §4–§5).

    santro chat                      interactive chat with streaming replies
    santro ask "what's on today?"    one question, one answer
    santro sessions                  recent conversations
    santro approvals                 what's waiting; `santro approvals approve <id>` / `deny <id>`
    santro kill                      stop everything Santro is doing
    santro voice start|stop|mute|unmute
    santro brief morning|evening     run a brief now and print it
    santro mode                      the voice mode; `santro mode list`, `santro mode set work`,
                                     `santro mode preview monster`
    santro status                    is the core up, which profile, voice, what's waiting

The core-track commands (``serve``, ``init``, ``paths``, ``doctor``, ``auth``) join this app through
``santro.__main__.register_core_commands``, so there is one ``santro`` entry point.

Like the app, this is only an API client: it never imports the brain, memory or sessions.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import sys
import threading
from collections.abc import Awaitable, Callable, Coroutine
from datetime import UTC, datetime
from enum import StrEnum
from typing import Annotated, Any

import typer
from rich.console import Console
from rich.markup import escape
from rich.table import Table

from santro.api.schemas import Approval, Session
from santro.interfaces.client import CoreClient, CoreError, EventFeed
from santro.interfaces.runs import (
    ApprovalDone,
    ApprovalNeeded,
    Finished,
    Reply,
    Step,
    Token,
    ToolFinished,
    ToolStarted,
    approvable_here,
    follow,
)

EXIT_ERROR = 1
EXIT_OFFLINE = 3

console = Console(highlight=False, soft_wrap=True)
errors = Console(stderr=True, highlight=False, soft_wrap=True)

Prompt = Callable[[str], Awaitable[str]]


def _settle(future: asyncio.Future[str], value: str) -> None:
    if not future.done():
        future.set_result(value)


async def ask_line(question: str) -> str:
    """Read a line without blocking the event loop (EOF or Ctrl+C = empty answer).

    A daemon thread, not ``asyncio.to_thread``: if the run is stopped while the question is
    open, the default executor would keep the process waiting for Enter.
    """
    loop = asyncio.get_running_loop()
    answer: asyncio.Future[str] = loop.create_future()

    def read() -> None:
        try:
            value = input(question)
        except (EOFError, KeyboardInterrupt):
            value = ""
        with contextlib.suppress(RuntimeError):  # the loop may be gone already
            loop.call_soon_threadsafe(_settle, answer, value)

    threading.Thread(target=read, name="santro-input", daemon=True).start()
    return await answer


def run[T](coro: Coroutine[Any, Any, T]) -> T:
    """Run a command, turning API errors into a one-line message and an exit code."""
    try:
        return asyncio.run(coro)
    except CoreError as exc:
        errors.print(f"[red]error:[/red] {escape(exc.message)}")
        raise typer.Exit(EXIT_OFFLINE if exc.code == "offline" else EXIT_ERROR) from None
    except KeyboardInterrupt:
        raise typer.Exit(130) from None


def ago(when: datetime, now: datetime | None = None) -> str:
    seconds = max(int(((now or datetime.now(UTC)) - when).total_seconds()), 0)
    if seconds < 60:
        return "just now"
    for size, unit in ((86_400, "d"), (3600, "h"), (60, "min")):
        if seconds >= size:
            return f"{seconds // size} {unit} ago"
    return "just now"  # pragma: no cover


def describe_args(approval: Approval, limit: int = 160) -> str:
    text = approval.preview or json.dumps(approval.args, ensure_ascii=False)
    return text if len(text) <= limit else text[: limit - 1] + "…"


def print_approval(approval: Approval) -> None:
    label = "outside content" if approval.untrusted_origin else approval.tier
    console.print(
        f"[yellow]Approval needed[/yellow] ({label}) [bold]{escape(approval.tool)}[/bold] "
        f"[dim]{approval.id}[/dim]"
    )
    console.print(f"  {escape(approval.reason)}")
    console.print(f"  [dim]{escape(describe_args(approval))}[/dim]")


# ----------------------------------------------------------------------------- one run


async def stream_run(
    core: CoreClient,
    feed: EventFeed,
    run_id: str,
    *,
    prompt: Prompt | None,
    show_steps: bool = True,
) -> bool:
    """Print one run as it happens. ``prompt`` asks about ``write`` approvals (None: don't ask,
    just say how to decide). True if the run succeeded."""
    streamed = False
    async for update in follow(feed, run_id):
        if isinstance(update, Token):
            console.print(update.delta, end="", markup=False)
            streamed = True
        elif isinstance(update, Step) and show_steps:
            console.print(f"[dim]· {escape(update.text)}[/dim]")
        elif isinstance(update, ToolStarted) and show_steps:
            console.print(f"[dim]· {escape(update.action.tool)}…[/dim]")
        elif isinstance(update, ToolFinished) and show_steps:
            if update.action.status not in ("succeeded", "running"):
                console.print(f"[dim]· {escape(update.action.tool)}: {update.action.status}[/dim]")
        elif isinstance(update, ApprovalNeeded):
            await handle_approval(core, update.approval, prompt)
        elif isinstance(update, ApprovalDone) and update.approval.status == "expired":
            console.print("[yellow]The approval expired.[/yellow]")
        elif isinstance(update, Reply):
            if not streamed:
                console.print(update.message.content, markup=False, end="")
            console.print()
        elif isinstance(update, Finished):
            if update.status == "failed":
                errors.print(f"[red]Failed:[/red] {escape(update.error or 'unknown error')}")
            elif update.status == "cancelled":
                console.print("[yellow]Cancelled.[/yellow]")
            return update.status == "succeeded"
    return False  # pragma: no cover - follow() always ends with Finished


async def handle_approval(core: CoreClient, approval: Approval, prompt: Prompt | None) -> None:
    print_approval(approval)
    if not approvable_here(approval):
        console.print("  [yellow]This one can only be approved in the Santro app.[/yellow]")
        return
    if prompt is None:
        console.print(f"  Decide with: santro approvals approve|deny {approval.id}")
        return
    answer = (await prompt("  Approve? [y/N] ")).strip().lower()
    try:
        decided = await core.decide(approval.id, answer in ("y", "yes"), "cli")
    except CoreError as exc:
        if exc.code != "conflict":  # someone else decided first, or it expired: say nothing
            raise
        return
    console.print(f"  [dim]{decided.status}[/dim]")


async def cancel_quietly(core: CoreClient, run_id: str) -> None:
    with contextlib.suppress(CoreError):
        await core.cancel(run_id)


async def ask_once(
    core: CoreClient, session_id: str, text: str, *, prompt: Prompt | None, show_steps: bool
) -> bool:
    async with core.events() as feed:
        accepted = await core.send(session_id, text)
        try:
            return await stream_run(
                core, feed, accepted.run_id, prompt=prompt, show_steps=show_steps
            )
        except asyncio.CancelledError:
            await cancel_quietly(core, accepted.run_id)
            raise


async def cli_session(core: CoreClient, session_id: str | None, *, new: bool) -> Session:
    """The given session, else the latest CLI one, else a new one."""
    if session_id:
        page = await core.sessions(limit=100)
        for session in page.items:
            if session.id == session_id:
                return session
        raise CoreError("not_found", f"No session {session_id}. See `santro sessions`.")
    if not new:
        page = await core.sessions(limit=50)
        latest = next((s for s in page.items if s.channel == "cli"), None)
        if latest is not None:
            return latest
    return await core.create_session("Command line", channel="cli")


# ----------------------------------------------------------------------------- commands

_version_text = "santro"


def _show_version(value: bool) -> None:
    # Module level: Typer resolves the (string) annotations that refer to it from globals.
    if value:
        console.print(_version_text, markup=False)
        raise typer.Exit(0)


def build_app(default: Callable[[], None] | None = None, version: str | None = None) -> typer.Typer:
    """The ``santro`` app. ``default`` runs when no command is given (the core: ``serve``);
    ``version`` is what ``--version`` prints."""
    app = typer.Typer(
        name="santro",
        help="Santro, your local assistant. Run with no command to start the core.",
        no_args_is_help=False,
        add_completion=False,
        rich_markup_mode=None,
        pretty_exceptions_enable=False,
    )

    global _version_text
    _version_text = version or "santro"

    @app.callback(invoke_without_command=True)
    def root(
        context: typer.Context,
        _version: Annotated[
            bool,
            typer.Option(
                "--version", callback=_show_version, is_eager=True, help="Show the version."
            ),
        ] = False,
    ) -> None:
        if context.invoked_subcommand is None:
            if default is None:
                console.print(context.get_help())
                raise typer.Exit(0)
            default()

    @app.command()
    def chat(
        session: Annotated[str | None, typer.Option(help="continue this session id")] = None,
        new: Annotated[bool, typer.Option("--new", help="start a new conversation")] = False,
    ) -> None:
        """Chat with Santro. /new starts over, /exit (or Ctrl+D) leaves, Ctrl+C stops a reply."""
        chat_loop(session, new)

    @app.command()
    def ask(
        text: Annotated[str, typer.Argument(help="what to ask")],
        session: Annotated[str | None, typer.Option(help="ask in this session id")] = None,
        quiet: Annotated[bool, typer.Option("--quiet", "-q", help="only print the reply")] = False,
    ) -> None:
        """Ask one question and print the answer (exit 1 if the run fails)."""
        if not run(_ask(text, session, quiet)):
            raise typer.Exit(EXIT_ERROR)

    @app.command()
    def sessions(limit: Annotated[int, typer.Option(min=1, max=100)] = 15) -> None:
        """List recent conversations."""
        run(_sessions(limit))

    approvals = typer.Typer(
        help="List pending approvals, or approve/deny one.", no_args_is_help=False
    )
    app.add_typer(approvals, name="approvals")

    @approvals.callback(invoke_without_command=True)
    def approvals_list(context: typer.Context) -> None:
        if context.invoked_subcommand is None:
            run(_approvals())

    @approvals.command("approve")
    def approvals_approve(
        approval_id: Annotated[str, typer.Argument(metavar="ID")],
        note: Annotated[str | None, typer.Option(help="a note for the record")] = None,
    ) -> None:
        """Approve a pending `write` approval (dangerous ones need the app)."""
        run(_decide(approval_id, True, note))

    @approvals.command("deny")
    def approvals_deny(
        approval_id: Annotated[str, typer.Argument(metavar="ID")],
        note: Annotated[str | None, typer.Option(help="a note for the record")] = None,
    ) -> None:
        """Deny a pending approval."""
        run(_decide(approval_id, False, note))

    @app.command()
    def kill() -> None:
        """Stop every run, cancel running actions and pending approvals, stop speaking."""
        run(_kill())

    @app.command()
    def voice(
        command: Annotated[VoiceCmd, typer.Argument(help="start, stop, mute or unmute")],
    ) -> None:
        """Start, stop, mute or unmute the voice process."""
        run(_voice(command))

    @app.command()
    def brief(kind: Annotated[BriefKind, typer.Argument()] = BriefKind.morning) -> None:
        """Run the morning or evening brief now and print it."""
        if not run(_brief(kind)):
            raise typer.Exit(EXIT_ERROR)

    mode = typer.Typer(help="Show, list, switch or preview voice modes.", no_args_is_help=False)
    app.add_typer(mode, name="mode")

    @mode.callback(invoke_without_command=True)
    def mode_show(context: typer.Context) -> None:
        if context.invoked_subcommand is None:
            run(_mode_show())

    @mode.command("list")
    def mode_list() -> None:
        """Every mode, with the active one marked."""
        run(_mode_list())

    @mode.command("set")
    def mode_set(mode_id: Annotated[str, typer.Argument(metavar="MODE")]) -> None:
        """Switch to MODE (normal, monster, light, work, or a custom mode)."""
        run(_mode_set(mode_id))

    @mode.command("preview")
    def mode_preview(
        mode_id: Annotated[str, typer.Argument(metavar="MODE")],
        text: Annotated[str | None, typer.Option(help="what to say (default: a sample)")] = None,
    ) -> None:
        """Hear MODE without switching to it (needs voice running)."""
        run(_mode_preview(mode_id, text))

    @app.command()
    def status() -> None:
        """Is the core up? Profile, models, voice, and what's waiting for you."""
        run(_status())

    return app


class VoiceCmd(StrEnum):
    start = "start"
    stop = "stop"
    mute = "mute"
    unmute = "unmute"


class BriefKind(StrEnum):
    morning = "morning"
    evening = "evening"


# ----------------------------------------------------------------------------- implementations


async def _open_chat(session_id: str | None, new: bool) -> Session:
    async with CoreClient() as core:
        await core.health()
        return await cli_session(core, session_id, new=new)


async def _new_chat() -> Session:
    async with CoreClient() as core:
        return await core.create_session("Command line", channel="cli")


async def _turn(session_id: str, text: str) -> None:
    async with CoreClient() as core:
        await ask_once(core, session_id, text, prompt=ask_line, show_steps=True)


def chat_loop(session_id: str | None, new: bool) -> None:
    """A REPL. Each turn runs in its own event loop, so Ctrl+C stops that reply (the core
    cancels the run) and the next prompt still works; Ctrl+C or Ctrl+D at the prompt leaves."""
    session = run(_open_chat(session_id, new))
    console.print(
        f"[bold]Santro[/bold] · {escape(session.title)} [dim]({session.id})[/dim]\n"
        "[dim]/new starts over · /exit leaves · Ctrl+C stops a reply[/dim]"
    )
    while True:
        try:
            text = input("\nyou › ").strip()
        except (EOFError, KeyboardInterrupt):
            console.print()
            return
        if not text:
            continue
        if text in ("/exit", "/quit"):
            return
        if text == "/new":
            session = run(_new_chat())
            console.print(f"[dim]New conversation ({session.id})[/dim]")
            continue
        console.print("[bold]santro ›[/bold] ", end="")
        try:
            asyncio.run(_turn(session.id, text))
        except KeyboardInterrupt:
            console.print("\n[yellow]Stopped.[/yellow]")
        except CoreError as exc:
            errors.print(f"[red]error:[/red] {escape(exc.message)}")
            if exc.code == "offline":
                raise typer.Exit(EXIT_OFFLINE) from None


async def _ask(text: str, session_id: str | None, quiet: bool) -> bool:
    async with CoreClient() as core:
        session = await cli_session(core, session_id, new=session_id is None)
        prompt = ask_line if sys.stdin.isatty() else None
        return await ask_once(core, session.id, text, prompt=prompt, show_steps=not quiet)


async def _sessions(limit: int) -> None:
    async with CoreClient() as core:
        page = await core.sessions(limit=limit)
    if not page.items:
        console.print("No conversations yet. Start one with `santro chat`.")
        return
    table = Table(box=None, pad_edge=False, header_style="bold")
    for column in ("id", "title", "channel", "messages", "updated"):
        table.add_column(column, justify="right" if column == "messages" else "left")
    for session in page.items:
        table.add_row(
            session.id,
            escape(session.title),
            session.channel,
            str(session.message_count),
            ago(session.updated_at),
        )
    console.print(table)


async def _approvals() -> None:
    async with CoreClient() as core:
        page = await core.approvals("pending")
    if not page.items:
        console.print("Nothing is waiting for approval.")
        return
    for approval in page.items:
        print_approval(approval)
        if approvable_here(approval):
            console.print(f"  santro approvals approve {approval.id}   (or deny)")
        else:
            console.print("  [yellow]Approve this one in the Santro app.[/yellow]")


async def _decide(approval_id: str, approve: bool, note: str | None) -> None:
    async with CoreClient() as core:
        if approve:
            pending = {a.id: a for a in (await core.approvals("pending")).items}
            current = pending.get(approval_id)
            if current is not None and not approvable_here(current):
                errors.print(
                    "[yellow]That approval is "
                    + ("based on outside content" if current.untrusted_origin else current.tier)
                    + ", so it can only be approved in the Santro app.[/yellow] "
                    "You can still deny it here."
                )
                raise typer.Exit(EXIT_ERROR)
        decided = await core.decide(approval_id, approve, "cli", note)
    console.print(
        f"{decided.status.capitalize()}: {escape(decided.tool)} [dim]({decided.id})[/dim]"
    )


async def _kill() -> None:
    async with CoreClient() as core:
        result = await core.kill()
    console.print(
        f"Stopped {result.cancelled_runs} run(s) and {result.cancelled_actions} action(s)"
        + ("; voice stopped speaking." if result.voice_stopped else ".")
    )


async def _voice(command: VoiceCmd) -> None:
    async with CoreClient() as core:
        status = await core.voice(command.value)
    state = status.state if status.running else "off"
    console.print(f"Voice: {state}")


async def _brief(kind: BriefKind) -> bool:
    async with CoreClient() as core, core.events() as feed:
        run_id = await core.brief(kind.value)
        return await stream_run(core, feed, run_id, prompt=None, show_steps=False)


async def _mode_show() -> None:
    async with CoreClient() as core:
        active = await core.active_mode()
    console.print(f"[bold]{escape(active.name)}[/bold] mode: {escape(active.tagline)}")
    for warning in active.warnings:
        console.print(f"[yellow]! {escape(warning)}[/yellow]")


async def _mode_list() -> None:
    async with CoreClient() as core:
        modes = await core.modes()
        active = await core.active_mode()
    table = Table(box=None, pad_edge=False)
    for column in ("", "Mode", "Voice", "About"):
        table.add_column(column)
    for item in modes:
        mark = "●" if item.id == active.id else ("×" if not item.available else " ")
        name = item.name + ("" if item.builtin else " (custom)")
        table.add_row(mark, escape(name), escape(item.tts.voice), escape(item.tagline))
    console.print(table)


async def _mode_set(mode_id: str) -> None:
    async with CoreClient() as core:
        switched = await core.switch_mode(mode_id.strip().lower())
    console.print(f"Switched to [bold]{escape(switched.name)}[/bold] mode.")


async def _mode_preview(mode_id: str, text: str | None) -> None:
    async with CoreClient() as core:
        said = await core.preview_mode(mode_id.strip().lower(), text)
    console.print(f"Speaking: {escape(said)}")


async def _status() -> None:
    async with CoreClient() as core:
        health = await core.health()
        pending = await core.approvals("pending")
        unread = await core.notifications(unread=True)
    voice = health.voice
    voice_text = (
        voice.state
        if voice.running
        else ("off" if voice.available else f"unavailable ({voice.reason or 'not installed'})")
    )
    rows = [
        ("Core", f"{health.status} · v{health.version} · contract {health.contract_version}"),
        ("Profile", health.profile),
        ("Mode", health.active_mode),
        ("Models", ", ".join(health.models_loaded) or "none loaded (is Ollama running?)"),
        ("Voice", voice_text),
        ("Approvals", f"{len(pending.items)} waiting"),
        ("Notifications", f"{len(unread.items)} unread"),
    ]
    table = Table(box=None, show_header=False, pad_edge=False)
    table.add_column(style="bold")
    table.add_column()
    for name, value in rows:
        table.add_row(name, escape(value))
    console.print(table)


def register_bot_command(app: typer.Typer) -> None:
    """``santro telegram``: run the Telegram bot (``santro.interfaces.telegram_bot``)."""

    @app.command()
    def telegram() -> None:
        """Run the Telegram bot (long polling) until Ctrl+C."""
        from santro.interfaces import telegram_bot

        token = telegram_bot.read_token()
        if not token:
            errors.print("No Telegram bot token yet. Run `santro auth telegram` first.")
            raise typer.Exit(EXIT_ERROR)
        run(telegram_bot.run_bot(token))
