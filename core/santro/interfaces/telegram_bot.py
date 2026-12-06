"""Telegram bot: chat with Santro from your phone (long polling, never a webhook).

    santro auth telegram     # store the token from @BotFather in the OS keyring
    santro telegram          # run the bot (the core must be running)

Only the chat in ``[telegram] allowed_chat_id`` is answered; anything else is ignored, with a log
line naming the chat so you can find your id. Messages go to a ``telegram`` session, and replies
stream by editing one message about once a second. ``write`` approvals get Approve/Deny buttons;
``dangerous`` ones (and ones based on outside content) can only be approved in the app, so they
only get Deny. Notifications the core routed to Telegram (``delivered_via``) are forwarded.

Commands: /status /kill /brief [evening] /mute /unmute /new.

This is an API client like the app: REST and the event stream only (``santro.interfaces.client``).
"""

from __future__ import annotations

import asyncio
import contextlib
import getpass
import re
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

import structlog

from santro.api.schemas import Approval, Notification
from santro.api.schemas.events import (
    AnyEvent,
    ApprovalRequestedEvent,
    ApprovalResolvedEvent,
    AssistantDoneEvent,
    AssistantTokenEvent,
    NotificationEvent,
    RunFinishedEvent,
    SettingsUpdatedEvent,
    ToolStartedEvent,
)
from santro.config.secrets import KeyringSecrets, SecretsUnavailableError
from santro.interfaces.client import CoreClient, CoreError, run_id_of
from santro.interfaces.runs import approvable_here

log = structlog.get_logger(__name__)

TELEGRAM_TOKEN = "telegram_token"  # noqa: S105 - keyring entry name, not a secret
TOKEN_PATTERN = re.compile(r"^\d{5,12}:[A-Za-z0-9_-]{30,}$")
MAX_TEXT = 4096  # Telegram's message limit
EDIT_EVERY_S = 1.0
SESSION_TITLE = "Telegram"
EARLY_RUNS = 20  # events for runs we haven't registered yet (the POST raced the stream)

Button = tuple[str, str]  # (label, callback data)
VOICE_NOTE_REPLY = (
    "I can't listen to voice messages here yet. Please type it. "
    "To talk to me, use the PC: say “hey jarvis” (or hold Ctrl+Alt+Space in the app)."
)


class Sender(Protocol):
    """The few Telegram calls the bridge needs (python-telegram-bot in production)."""

    async def send(self, chat_id: int, text: str, buttons: list[Button] | None = None) -> int: ...

    async def edit(
        self, chat_id: int, message_id: int, text: str, buttons: list[Button] | None = None
    ) -> None: ...

    async def answer(self, query_id: str, text: str) -> None: ...


def clip(text: str) -> str:
    return text if len(text) <= MAX_TEXT else text[: MAX_TEXT - 1] + "…"


@dataclass
class RunView:
    """One reply being streamed into one Telegram message."""

    chat_id: int
    message_id: int
    text: str = ""
    status: str = "…"
    dirty: bool = False
    done: asyncio.Event = field(default_factory=asyncio.Event)

    def render(self) -> str:
        return clip(self.text.strip() or self.status)


@dataclass
class ApprovalPrompt:
    chat_id: int
    message_id: int


class TelegramBridge:
    def __init__(
        self, core: CoreClient, sender: Sender, *, edit_every_s: float = EDIT_EVERY_S
    ) -> None:
        self.core = core
        self.sender = sender
        self.edit_every_s = edit_every_s
        self.allowed_chat_id: int | None = None
        self.enabled = False
        self.session_id: str | None = None
        self.runs: dict[str, RunView] = {}
        self._early: OrderedDict[str, list[AnyEvent]] = OrderedDict()
        self._approvals: dict[str, ApprovalPrompt] = {}
        self._brief_until = 0.0  # skip the brief notification for a brief we just streamed
        self._stopped = asyncio.Event()
        self._listener: asyncio.Task[None] | None = None
        self.connected = asyncio.Event()

    # ----------------------------------------------------------------------------- setup

    async def load_settings(self) -> None:
        settings = await self.core.settings()
        self.enabled = settings.telegram.enabled
        self.allowed_chat_id = settings.telegram.allowed_chat_id

    def allowed(self, chat_id: int) -> bool:
        if self.enabled and chat_id == self.allowed_chat_id:
            return True
        log.info(
            "telegram chat ignored: not [telegram] allowed_chat_id (or telegram is disabled)",
            chat_id=chat_id,
        )
        return False

    async def session(self, *, new: bool = False) -> str:
        if self.session_id and not new:
            return self.session_id
        if not new:
            page = await self.core.sessions(limit=50)
            latest = next((s for s in page.items if s.channel == "telegram"), None)
            if latest is not None:
                self.session_id = latest.id
                return latest.id
        created = await self.core.create_session(SESSION_TITLE, channel="telegram")
        self.session_id = created.id
        return created.id

    # ----------------------------------------------------------------------------- events

    async def listen(self) -> None:
        """Follow the core's events until ``stop()``, reconnecting with backoff."""
        self._listener = asyncio.current_task()
        backoff = 1.0
        while not self._stopped.is_set():
            try:
                async with self.core.events() as feed:
                    await self.load_settings()
                    self.connected.set()
                    backoff = 1.0
                    async for event in feed:
                        await self.dispatch(event)
            except CoreError as exc:
                log.warning("telegram bot lost the core", error=exc.message)
            except asyncio.CancelledError:
                if self._stopped.is_set():
                    return  # stop() interrupts the wait for the next event
                raise
            self.connected.clear()
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._stopped.wait(), backoff)
            backoff = min(backoff * 2, 30.0)

    def stop(self) -> None:
        self._stopped.set()
        if self._listener is not None and not self._listener.done():
            self._listener.cancel()

    async def dispatch(self, event: AnyEvent) -> None:
        if isinstance(event, SettingsUpdatedEvent):
            self.enabled = event.data.settings.telegram.enabled
            self.allowed_chat_id = event.data.settings.telegram.allowed_chat_id
            return
        if isinstance(event, NotificationEvent):
            await self.forward(event.data.notification)
            return
        if isinstance(event, ApprovalRequestedEvent):
            await self.ask_approval(event.data.approval)
        elif isinstance(event, ApprovalResolvedEvent):
            await self.approval_resolved(event.data.approval)
        run_id = run_id_of(event)
        if run_id is None:
            return
        view = self.runs.get(run_id)
        if view is None:
            self._remember_early(run_id, event)
            return
        await self.apply(run_id, view, event)

    def _remember_early(self, run_id: str, event: AnyEvent) -> None:
        self._early.setdefault(run_id, []).append(event)
        self._early.move_to_end(run_id)
        while len(self._early) > EARLY_RUNS:
            self._early.popitem(last=False)

    async def track(self, run_id: str, view: RunView) -> None:
        """Start streaming ``run_id`` into ``view`` (replaying events that came first)."""
        self.runs[run_id] = view
        for event in self._early.pop(run_id, []):
            await self.apply(run_id, view, event)

    async def apply(self, run_id: str, view: RunView, event: AnyEvent) -> None:
        if isinstance(event, AssistantTokenEvent):
            view.text += event.data.delta
            view.dirty = True
        elif isinstance(event, ToolStartedEvent) and not view.text:
            view.status = f"… {event.data.action.tool}"
            view.dirty = True
        elif isinstance(event, AssistantDoneEvent):
            view.text = event.data.message.content
            view.dirty = True
        elif isinstance(event, RunFinishedEvent):
            if event.data.status == "failed":
                reason = event.data.error.message if event.data.error else "something went wrong"
                view.text = (view.text + f"\n\n⚠️ {reason}").strip()
            elif event.data.status == "cancelled":
                view.text = (view.text + "\n\n(stopped)").strip()
            view.dirty = True
            await self.flush(view)
            view.done.set()
            self.runs.pop(run_id, None)

    async def flush(self, view: RunView) -> None:
        if not view.dirty:
            return
        view.dirty = False
        await self.sender.edit(view.chat_id, view.message_id, view.render())

    async def stream(self, run_id: str, view: RunView, timeout_s: float = 600.0) -> None:
        """Edit the message about once a second until the run finishes."""
        await self.track(run_id, view)
        deadline = time.monotonic() + timeout_s
        while not view.done.is_set() and time.monotonic() < deadline:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(view.done.wait(), self.edit_every_s)
            if not view.done.is_set():
                await self.flush(view)
        self.runs.pop(run_id, None)

    # ----------------------------------------------------------------------------- approvals

    async def ask_approval(self, approval: Approval) -> None:
        chat = self.allowed_chat_id
        if chat is None or approval.session_id != self.session_id:
            return
        what = approval.preview or ", ".join(f"{k}={v}" for k, v in approval.args.items())
        text = clip(f"Approve {approval.tool}?\n{approval.reason}\n\n{what}")
        buttons: list[Button] = [("Deny", f"ap:{approval.id}:n")]
        if approvable_here(approval):
            buttons.insert(0, ("Approve", f"ap:{approval.id}:y"))
        else:
            why = "it's based on outside content" if approval.untrusted_origin else "it's dangerous"
            text = clip(text + f"\n\nApprove this in the Santro app ({why}).")
        message_id = await self.sender.send(chat, text, buttons)
        self._approvals[approval.id] = ApprovalPrompt(chat, message_id)

    async def approval_resolved(self, approval: Approval) -> None:
        prompt = self._approvals.pop(approval.id, None)
        if prompt is None:
            return
        by = (
            f" in the {approval.resolved_by}"
            if approval.resolved_by not in (None, "telegram")
            else ""
        )
        await self.sender.edit(
            prompt.chat_id, prompt.message_id, f"{approval.tool}: {approval.status}{by}."
        )

    async def on_button(self, chat_id: int, query_id: str, data: str) -> None:
        if not self.allowed(chat_id):
            return
        mode = re.fullmatch(r"mode:([a-z][a-z0-9_-]{0,31})", data)
        if mode is not None:
            try:
                switched = await self.core.switch_mode(mode.group(1), "telegram")
            except CoreError as exc:
                await self.sender.answer(query_id, exc.message[:190])
                return
            await self.sender.answer(query_id, f"{switched.name} mode")
            await self.sender.send(chat_id, f"Switched to {switched.name} mode.")
            return
        match = re.fullmatch(r"ap:([A-Za-z0-9_]+):([yn])", data)
        if match is None:
            await self.sender.answer(query_id, "That button is out of date.")
            return
        approval_id, choice = match.groups()
        try:
            decided = await self.core.decide(approval_id, choice == "y", "telegram")
        except CoreError as exc:
            await self.sender.answer(query_id, exc.message[:190])
            return
        await self.sender.answer(query_id, decided.status.capitalize())

    # ----------------------------------------------------------------------------- notifications

    async def forward(self, notification: Notification) -> None:
        chat = self.allowed_chat_id
        if chat is None or not self.enabled or "telegram" not in notification.delivered_via:
            return
        if notification.kind == "brief" and time.monotonic() < self._brief_until:
            return  # we just streamed this brief into the chat
        icon = "❗" if notification.priority == "high" else "🔔"
        text = f"{icon} {notification.title}\n{notification.body}"
        if notification.link:
            text += f"\n{notification.link}"
        await self.sender.send(chat, clip(text))

    # ----------------------------------------------------------------------------- messages

    async def on_text(self, chat_id: int, text: str) -> None:
        if not self.allowed(chat_id) or not text.strip():
            return
        try:
            session_id = await self.session()
            accepted = await self.core.send(session_id, text.strip())
        except CoreError as exc:
            await self.sender.send(chat_id, f"⚠️ {exc.message}")
            return
        message_id = await self.sender.send(chat_id, "…")
        await self.stream(accepted.run_id, RunView(chat_id, message_id))

    async def on_voice_note(self, chat_id: int) -> None:
        """Voice notes aren't transcribed here (speech runs on the PC): explain, don't ignore."""
        if not self.allowed(chat_id):
            return
        await self.sender.send(
            chat_id,
            VOICE_NOTE_REPLY,
        )

    async def on_command(self, chat_id: int, command: str, args: list[str]) -> None:
        if not self.allowed(chat_id):
            return
        handler = self.commands.get(command)
        if handler is None:
            await self.sender.send(chat_id, "Commands: " + " ".join(f"/{c}" for c in self.commands))
            return
        try:
            await handler(chat_id, args)
        except CoreError as exc:
            await self.sender.send(chat_id, f"⚠️ {exc.message}")

    @property
    def commands(self) -> dict[str, Callable[[int, list[str]], Awaitable[None]]]:
        return {
            "status": self._status,
            "kill": self._kill,
            "brief": self._brief,
            "mute": self._mute,
            "unmute": self._unmute,
            "new": self._new,
            "mode": self._mode,
            "help": self._help,
            "start": self._help,
        }

    async def _status(self, chat_id: int, _args: list[str]) -> None:
        health = await self.core.health()
        pending = await self.core.approvals("pending")
        voice = health.voice.state if health.voice.running else "off"
        models = ", ".join(health.models_loaded) or "none loaded"
        await self.sender.send(
            chat_id,
            f"Santro is {health.status} (v{health.version}, {health.profile} profile, "
            f"{health.active_mode} mode)\n"
            f"Models: {models}\nVoice: {voice}\nWaiting for approval: {len(pending.items)}",
        )

    async def _kill(self, chat_id: int, _args: list[str]) -> None:
        result = await self.core.kill()
        await self.sender.send(
            chat_id,
            f"Stopped {result.cancelled_runs} run(s) and {result.cancelled_actions} action(s).",
        )

    async def _brief(self, chat_id: int, args: list[str]) -> None:
        evening = bool(args) and args[0].lower().startswith("even")
        kind: Literal["morning", "evening"] = "evening" if evening else "morning"
        run_id = await self.core.brief(kind)
        self._brief_until = time.monotonic() + 120
        message_id = await self.sender.send(chat_id, f"Preparing your {kind} brief…")
        await self.stream(run_id, RunView(chat_id, message_id))

    async def _mute(self, chat_id: int, _args: list[str]) -> None:
        await self.core.voice("mute")
        await self.sender.send(chat_id, "Muted. Santro won't listen or speak until /unmute.")

    async def _unmute(self, chat_id: int, _args: list[str]) -> None:
        await self.core.voice("unmute")
        await self.sender.send(chat_id, "Unmuted.")

    async def _mode(self, chat_id: int, args: list[str]) -> None:
        """``/mode`` shows the modes as buttons; ``/mode work`` switches straight away."""
        if args:
            switched = await self.core.switch_mode(args[0].strip().lower(), "telegram")
            await self.sender.send(chat_id, f"Switched to {switched.name} mode.")
            return
        modes = await self.core.modes()
        active = await self.core.active_mode()
        buttons: list[Button] = [
            (("● " if m.id == active.id else "") + m.name, f"mode:{m.id}")
            for m in modes
            if m.available
        ]
        await self.sender.send(
            chat_id, f"I'm in {active.name} mode: {active.tagline}\nPick a mode:", buttons
        )

    async def _new(self, chat_id: int, _args: list[str]) -> None:
        await self.session(new=True)
        await self.sender.send(chat_id, "New conversation started.")

    async def _help(self, chat_id: int, _args: list[str]) -> None:
        await self.sender.send(
            chat_id,
            "Talk to me here like in the app.\n"
            "/status what Santro is doing · /brief [evening] · /kill stop everything\n"
            "/mute /unmute voice · /mode [work] how I sound · /new start a fresh conversation",
        )


# ============================================================================= python-telegram-bot


class PtbSender:
    """``Sender`` over a python-telegram-bot ``Bot``."""

    def __init__(self, bot: Any) -> None:
        self.bot = bot

    @staticmethod
    def _markup(buttons: list[Button] | None) -> Any:
        if not buttons:
            return None
        from telegram import InlineKeyboardButton, InlineKeyboardMarkup

        return InlineKeyboardMarkup(
            [[InlineKeyboardButton(label, callback_data=data) for label, data in buttons]]
        )

    async def send(self, chat_id: int, text: str, buttons: list[Button] | None = None) -> int:
        message = await self.bot.send_message(chat_id, text, reply_markup=self._markup(buttons))
        return int(message.message_id)

    async def edit(
        self, chat_id: int, message_id: int, text: str, buttons: list[Button] | None = None
    ) -> None:
        from telegram.error import BadRequest

        try:
            await self.bot.edit_message_text(
                text, chat_id=chat_id, message_id=message_id, reply_markup=self._markup(buttons)
            )
        except BadRequest as exc:
            if "not modified" not in str(exc).lower():
                raise

    async def answer(self, query_id: str, text: str) -> None:
        await self.bot.answer_callback_query(query_id, text=text)


def register_handlers(application: Any, bridge: TelegramBridge) -> None:
    """Route Telegram updates to the bridge (text, the commands, and button presses)."""
    from telegram.ext import CallbackQueryHandler, CommandHandler, MessageHandler, filters

    async def text(update: Any, _context: Any) -> None:
        if update.effective_chat and update.effective_message:
            await bridge.on_text(update.effective_chat.id, update.effective_message.text or "")

    async def command(update: Any, context: Any) -> None:
        message = update.effective_message
        if update.effective_chat and message and message.text:
            name = message.text.split()[0].lstrip("/").split("@")[0].lower()
            await bridge.on_command(update.effective_chat.id, name, list(context.args or []))

    async def voice_note(update: Any, _context: Any) -> None:
        if update.effective_chat:
            await bridge.on_voice_note(update.effective_chat.id)

    async def button(update: Any, _context: Any) -> None:
        query = update.callback_query
        if query and query.message and query.data:
            await bridge.on_button(query.message.chat.id, query.id, query.data)

    application.add_handler(CommandHandler(list(bridge.commands), command, block=False))
    application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, text, block=False))
    application.add_handler(
        MessageHandler(filters.VOICE | filters.AUDIO | filters.VIDEO_NOTE, voice_note, block=False)
    )
    application.add_handler(CallbackQueryHandler(button, block=False))


def build_application(token: str) -> Any:
    from telegram.ext import Application

    return Application.builder().token(token).build()


async def run_bot(token: str) -> None:
    """Long-poll Telegram and follow the core until Ctrl+C."""
    application = build_application(token)
    async with CoreClient() as core, application:
        await core.health()
        bridge = TelegramBridge(core, PtbSender(application.bot))
        await bridge.load_settings()
        if not bridge.enabled or bridge.allowed_chat_id is None:
            print(
                "Telegram isn't enabled yet. Set [telegram] enabled = true and allowed_chat_id in "
                "santro.toml (or the app's Settings). Until then every chat is ignored, and each "
                "one that tries is logged below with its chat_id, so you can find yours."
            )
        register_handlers(application, bridge)
        listener = asyncio.create_task(bridge.listen())
        await application.start()
        assert application.updater is not None
        await application.updater.start_polling(drop_pending_updates=True)
        me = await application.bot.get_me()
        print(f"Santro is on Telegram as @{me.username}. Ctrl+C stops the bot.")
        try:
            await asyncio.Event().wait()
        finally:
            bridge.stop()
            await application.updater.stop()
            await application.stop()
            with contextlib.suppress(asyncio.CancelledError):
                await listener


def read_token() -> str | None:
    return KeyringSecrets().get(TELEGRAM_TOKEN)


def store_token(token: str | None = None) -> int:
    """``santro auth telegram``: save the bot token in the keyring."""
    value = (token or getpass.getpass("Telegram bot token from @BotFather: ")).strip()
    if not TOKEN_PATTERN.fullmatch(value):
        print("That doesn't look like a bot token (it's like 123456789:AA…).")
        return 2
    try:
        KeyringSecrets().set(TELEGRAM_TOKEN, value)
    except SecretsUnavailableError as exc:
        print(f"error: {exc}")
        return 1
    print("Saved the Telegram bot token in your keyring. Start the bot with `santro telegram`.")
    return 0
