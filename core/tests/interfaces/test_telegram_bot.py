"""The Telegram bridge against the mock server, with a fake Telegram (no network) — plus the
python-telegram-bot wiring checked on a mocked ``Application``."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any, ClassVar
from unittest.mock import MagicMock

import httpx
import pytest
from telegram.ext import CallbackQueryHandler, CommandHandler, MessageHandler

from santro.interfaces import telegram_bot
from santro.interfaces.client import CoreClient
from santro.interfaces.telegram_bot import Button, TelegramBridge, register_handlers
from tests.contract.harness import LiveServer

CHAT = 4242
STRANGER = 666


@dataclass
class FakeTelegram:
    sent: list[tuple[int, int, str, list[Button] | None]] = field(default_factory=list)
    edits: list[tuple[int, int, str]] = field(default_factory=list)
    answers: list[tuple[str, str]] = field(default_factory=list)
    _next_id: int = 100

    async def send(self, chat_id: int, text: str, buttons: list[Button] | None = None) -> int:
        self._next_id += 1
        self.sent.append((chat_id, self._next_id, text, buttons))
        return self._next_id

    async def edit(
        self, chat_id: int, message_id: int, text: str, buttons: list[Button] | None = None
    ) -> None:
        self.edits.append((chat_id, message_id, text))

    async def answer(self, query_id: str, text: str) -> None:
        self.answers.append((query_id, text))

    def last_text(self, message_id: int) -> str:
        edited = [t for _c, m, t in self.edits if m == message_id]
        if edited:
            return edited[-1]
        return next(t for _c, m, t, _b in self.sent if m == message_id)


@pytest.fixture
async def bot(
    mock: LiveServer, rest: httpx.AsyncClient
) -> AsyncIterator[tuple[TelegramBridge, FakeTelegram]]:
    response = await rest.patch(
        "/settings", json={"telegram": {"enabled": True, "allowed_chat_id": CHAT}}
    )
    assert response.status_code == 200
    telegram = FakeTelegram()
    async with CoreClient() as core:
        bridge = TelegramBridge(core, telegram, edit_every_s=0.1)
        listener = asyncio.create_task(bridge.listen())
        await asyncio.wait_for(bridge.connected.wait(), 10)
        try:
            yield bridge, telegram
        finally:
            bridge.stop()
            await asyncio.wait_for(listener, 10)


async def wait_until(check: Any, timeout: float = 10.0) -> None:
    async with asyncio.timeout(timeout):
        while not check():
            await asyncio.sleep(0.02)


async def test_only_the_allowed_chat_is_answered(
    bot: tuple[TelegramBridge, FakeTelegram], rest: httpx.AsyncClient
) -> None:
    bridge, telegram = bot
    before = len((await rest.get("/sessions")).json()["items"])
    await bridge.on_text(STRANGER, "hello?")
    await bridge.on_command(STRANGER, "kill", [])
    await bridge.on_button(STRANGER, "q1", "ap:apr_x:y")
    assert telegram.sent == [] and telegram.answers == []
    assert len((await rest.get("/sessions")).json()["items"]) == before, "nothing reached the core"


async def test_reply_streams_into_one_message(
    bot: tuple[TelegramBridge, FakeTelegram], rest: httpx.AsyncClient
) -> None:
    bridge, telegram = bot
    bridge.edit_every_s = 0.005  # the test mock streams a whole reply in well under a second
    await bridge.on_text(CHAT, "what's the weather like")
    [(chat, placeholder, first, _)] = telegram.sent
    assert (chat, first) == (CHAT, "…")
    session = (await rest.get(f"/sessions/{bridge.session_id}")).json()
    assert session["channel"] == "telegram"
    messages = (await rest.get(f"/sessions/{bridge.session_id}/messages")).json()["items"]
    final = messages[-1]["content"]
    assert telegram.last_text(placeholder) == final
    texts = [t for _c, m, t in telegram.edits if m == placeholder]
    assert len(texts) >= 2, "edited while streaming, not only at the end"
    assert all(final.startswith(t.removesuffix("…").strip()) or t.startswith("…") for t in texts)

    await bridge.on_text(CHAT, "and tomorrow?")
    later = (await rest.get(f"/sessions/{bridge.session_id}/messages")).json()["items"]
    users = [m["content"] for m in later if m["role"] == "user"]
    assert users[-2:] == ["what's the weather like", "and tomorrow?"]
    assert len(users) > 2, "it continued the existing Telegram conversation (seeded by the mock)"


async def test_write_approval_with_buttons(
    bot: tuple[TelegramBridge, FakeTelegram], rest: httpx.AsyncClient
) -> None:
    bridge, telegram = bot
    reply = asyncio.create_task(bridge.on_text(CHAT, "approve filing an issue"))
    await wait_until(lambda: any(b for *_x, b in telegram.sent if b))
    _chat, prompt_id, text, buttons = next(s for s in telegram.sent if s[3])
    assert text.startswith("Approve github.create_issue?")
    assert buttons is not None and [label for label, _ in buttons] == ["Approve", "Deny"]
    await bridge.on_button(CHAT, "q1", buttons[0][1])
    assert telegram.answers == [("q1", "Approved")]
    await asyncio.wait_for(reply, 10)
    assert telegram.last_text(prompt_id) == "github.create_issue: approved."
    approval = (await rest.get("/approvals")).json()["items"][0]
    assert approval["resolved_by"] == "telegram"


async def test_dangerous_approval_points_to_the_app(
    bot: tuple[TelegramBridge, FakeTelegram], rest: httpx.AsyncClient
) -> None:
    bridge, telegram = bot
    reply = asyncio.create_task(bridge.on_text(CHAT, "approve a dangerous shell command"))
    await wait_until(lambda: any(b for *_x, b in telegram.sent if b))
    _chat, prompt_id, text, buttons = next(s for s in telegram.sent if s[3])
    assert "Approve this in the Santro app (it's dangerous)" in text
    assert buttons is not None and [label for label, _ in buttons] == ["Deny"]
    approval_id = buttons[0][1].split(":")[1]

    # A forged "approve" callback is refused by the core, and the user is told why.
    await bridge.on_button(CHAT, "q1", f"ap:{approval_id}:y")
    assert "only be approved in the Santro app" in telegram.answers[-1][1]
    # Approving in the app updates the Telegram prompt.
    await rest.post(f"/approvals/{approval_id}", json={"decision": "approve"})
    await asyncio.wait_for(reply, 10)
    assert telegram.last_text(prompt_id) == "shell.run: approved in the app."


async def test_untrusted_approval_is_app_only(bot: tuple[TelegramBridge, FakeTelegram]) -> None:
    bridge, telegram = bot
    reply = asyncio.create_task(bridge.on_text(CHAT, "approve sending an untrusted email"))
    await wait_until(lambda: any(b for *_x, b in telegram.sent if b))
    _chat, _prompt, text, buttons = next(s for s in telegram.sent if s[3])
    assert "based on outside content" in text
    assert buttons is not None and len(buttons) == 1
    await bridge.on_button(CHAT, "q1", buttons[0][1])
    assert telegram.answers[-1] == ("q1", "Denied")
    await asyncio.wait_for(reply, 10)


async def test_voice_notes_get_an_explanation(bot: tuple[TelegramBridge, FakeTelegram]) -> None:
    bridge, telegram = bot
    await bridge.on_voice_note(STRANGER)
    assert telegram.sent == []
    await bridge.on_voice_note(CHAT)
    assert telegram.sent[-1][2] == telegram_bot.VOICE_NOTE_REPLY
    assert "type it" in telegram_bot.VOICE_NOTE_REPLY


async def test_failed_run_and_bad_buttons(bot: tuple[TelegramBridge, FakeTelegram]) -> None:
    bridge, telegram = bot
    await bridge.on_text(CHAT, "this will fail")
    placeholder = telegram.sent[0][1]
    assert "⚠️" in telegram.last_text(placeholder)
    await bridge.on_button(CHAT, "q9", "something-else")
    assert telegram.answers[-1] == ("q9", "That button is out of date.")


async def test_commands(bot: tuple[TelegramBridge, FakeTelegram], rest: httpx.AsyncClient) -> None:
    bridge, telegram = bot
    await bridge.on_command(CHAT, "status", [])
    assert telegram.sent[-1][2].startswith("Santro is ok")
    await bridge.on_command(CHAT, "mute", [])
    assert (await rest.get("/health")).json()["voice"]["state"] == "muted"
    await bridge.on_command(CHAT, "unmute", [])
    assert (await rest.get("/health")).json()["voice"]["state"] == "idle"
    await bridge.on_text(CHAT, "hello")
    first = bridge.session_id
    await bridge.on_command(CHAT, "new", [])
    assert bridge.session_id != first and telegram.sent[-1][2] == "New conversation started."
    await bridge.on_command(CHAT, "kill", [])
    assert telegram.sent[-1][2].startswith("Stopped 0 run(s)")
    await bridge.on_command(CHAT, "brief", [])
    brief_id = next(m for _c, m, t, _b in telegram.sent if t.startswith("Preparing your morning"))
    assert "Good morning" in telegram.last_text(brief_id)
    await bridge.on_command(CHAT, "nope", [])
    assert telegram.sent[-1][2].startswith("Commands: /status")


async def test_mode_command_and_buttons(
    bot: tuple[TelegramBridge, FakeTelegram], rest: httpx.AsyncClient
) -> None:
    bridge, telegram = bot
    await bridge.on_command(CHAT, "mode", [])
    _chat, _id, text, buttons = telegram.sent[-1]
    assert text.startswith("I'm in Normal mode")
    assert buttons is not None
    assert [label for label, _ in buttons] == ["● Normal", "Monster", "Light", "Work"]
    await bridge.on_button(CHAT, "q1", "mode:monster")
    assert telegram.answers[-1] == ("q1", "Monster mode")
    assert (await rest.get("/health")).json()["active_mode"] == "monster"
    await bridge.on_command(CHAT, "mode", ["WORK"])
    assert telegram.sent[-1][2] == "Switched to Work mode."
    await bridge.on_button(CHAT, "q2", "mode:pirate")
    assert telegram.answers[-1][0] == "q2" and "pirate" in telegram.answers[-1][1].lower()
    await bridge.on_command(CHAT, "mode", ["pirate"])
    assert telegram.sent[-1][2].startswith("⚠️")


async def test_notifications_follow_delivered_via(
    bot: tuple[TelegramBridge, FakeTelegram], rest: httpx.AsyncClient
) -> None:
    _bridge, telegram = bot
    await rest.post("/mock/notify", json={"title": "App only", "channels": ["app"]})
    await rest.post(
        "/mock/notify",
        json={
            "title": "CI failed",
            "body": "tests on main",
            "priority": "high",
            "link": "https://github.com/santheesh73/SANTRO/actions",
            "channels": ["app", "telegram"],
        },
    )
    await wait_until(lambda: telegram.sent)
    await asyncio.sleep(0.2)
    assert [t for *_x, t, _b in telegram.sent] == [
        "❗ CI failed\ntests on main\nhttps://github.com/santheesh73/SANTRO/actions"
    ]


async def test_settings_changes_apply_live(
    bot: tuple[TelegramBridge, FakeTelegram], rest: httpx.AsyncClient
) -> None:
    bridge, telegram = bot
    await rest.patch("/settings", json={"telegram": {"allowed_chat_id": STRANGER}})
    await wait_until(lambda: bridge.allowed_chat_id == STRANGER)
    await bridge.on_command(CHAT, "status", [])
    assert telegram.sent == []
    await rest.patch("/settings", json={"telegram": {"enabled": False}})
    await wait_until(lambda: not bridge.enabled)
    await bridge.on_command(STRANGER, "status", [])
    assert telegram.sent == []


# ----------------------------------------------------------------------------- PTB wiring


class RecordingBridge:
    commands: ClassVar[dict[str, None]] = {"status": None, "kill": None}

    def __init__(self) -> None:
        self.calls: list[tuple[Any, ...]] = []

    async def on_text(self, chat_id: int, text: str) -> None:
        self.calls.append(("text", chat_id, text))

    async def on_command(self, chat_id: int, name: str, args: list[str]) -> None:
        self.calls.append(("command", chat_id, name, args))

    async def on_button(self, chat_id: int, query_id: str, data: str) -> None:
        self.calls.append(("button", chat_id, query_id, data))

    async def on_voice_note(self, chat_id: int) -> None:
        self.calls.append(("voice", chat_id))


async def test_handlers_route_updates_to_the_bridge() -> None:
    application = MagicMock()
    bridge = RecordingBridge()
    register_handlers(application, bridge)  # type: ignore[arg-type]
    handlers = [call.args[0] for call in application.add_handler.call_args_list]
    assert [type(h) for h in handlers] == [
        CommandHandler,
        MessageHandler,
        MessageHandler,
        CallbackQueryHandler,
    ]
    commands, texts, voices, buttons = handlers
    assert commands.commands == frozenset({"status", "kill"})

    chat = SimpleNamespace(id=CHAT)
    await texts.callback(
        SimpleNamespace(effective_chat=chat, effective_message=SimpleNamespace(text="hi")), None
    )
    await commands.callback(
        SimpleNamespace(
            effective_chat=chat, effective_message=SimpleNamespace(text="/kill@SantroBot now")
        ),
        SimpleNamespace(args=["now"]),
    )
    query = SimpleNamespace(id="q1", data="ap:apr_1:y", message=SimpleNamespace(chat=chat))
    await buttons.callback(SimpleNamespace(callback_query=query), None)
    await voices.callback(SimpleNamespace(effective_chat=chat), None)
    assert bridge.calls == [
        ("text", CHAT, "hi"),
        ("command", CHAT, "kill", ["now"]),
        ("button", CHAT, "q1", "ap:apr_1:y"),
        ("voice", CHAT),
    ]


async def test_ptb_sender_ignores_unchanged_edits() -> None:
    from telegram.error import BadRequest

    bot = MagicMock()
    bot.send_message = MagicMock(return_value=_done(SimpleNamespace(message_id=7)))
    bot.edit_message_text = MagicMock(side_effect=BadRequest("Message is not modified"))
    sender = telegram_bot.PtbSender(bot)
    assert await sender.send(CHAT, "hi", [("Approve", "ap:x:y")]) == 7
    markup = bot.send_message.call_args.kwargs["reply_markup"]
    assert markup.inline_keyboard[0][0].callback_data == "ap:x:y"
    await sender.edit(CHAT, 7, "same")  # no exception
    bot.edit_message_text = MagicMock(side_effect=BadRequest("Chat not found"))
    with pytest.raises(BadRequest):
        await sender.edit(CHAT, 7, "x")


def _done(value: Any) -> asyncio.Future[Any]:
    future: asyncio.Future[Any] = asyncio.get_event_loop().create_future()
    future.set_result(value)
    return future


def test_store_token_validates_and_uses_the_keyring(monkeypatch: pytest.MonkeyPatch) -> None:
    saved: dict[str, str] = {}

    class FakeKeyring:
        def set(self, name: str, value: str) -> None:
            saved[name] = value

        def get(self, name: str) -> str | None:
            return saved.get(name)

    monkeypatch.setattr(telegram_bot, "KeyringSecrets", FakeKeyring)
    assert telegram_bot.store_token("not-a-token") == 2 and saved == {}
    token = "123456789:" + "A" * 35
    assert telegram_bot.store_token(f"  {token}\n") == 0
    assert saved == {"telegram_token": token} and telegram_bot.read_token() == token
