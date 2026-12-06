from __future__ import annotations

from typing import Any

import pytest

from santro.api.schemas import Settings
from santro.brain.fastpath import (
    FAST_PATH_TOOLS,
    INTENT_NAMES,
    FastPath,
    canonical_app,
    format_todos,
    normalize,
)
from santro.config.profiles import PROFILE_MODELS

SETTINGS = Settings.model_validate(
    {
        "profile": "lite",
        "models": PROFILE_MODELS["lite"].model_dump(),
        "user": {"name": "Santheesh", "timezone": "Asia/Kolkata"},
    }
)
FP = FastPath()

# (utterance, intent, tool, args subset)
CASES: list[tuple[str, str, str | None, dict[str, Any]]] = [
    ("open vs code", "open_app", "apps.launch", {"name": "vscode"}),
    # P10 eval findings (core/evals/seed): phrasings that used to miss or misfire
    ("open up chrome", "open_app", "apps.launch", {"name": "chrome"}),
    ("put the volume at 40", "volume_set", "media.volume_set", {"level": 40}),
    ("turn the volume up a bit", "volume_up", "media.volume_change", {"delta": 10}),
    ("turn it down a little", "volume_down", "media.volume_change", {"delta": -10}),
    ("go back to the previous track", "media_previous", "media.previous", {}),
    ("go back one song", "media_previous", "media.previous", {}),
    ("what day is it today", "day", None, {}),
    ("remind me to call mom", "add_todo", "notes.todo_add", {"text": "call mom"}),
    ("open code", "open_app", "apps.launch", {"name": "vscode"}),
    # Male/female voice for Santro's replies
    ("use a female voice", "voice_gender", None, {"gender": "female"}),
    ("hey jarvis, switch to a male voice", "voice_gender", None, {"gender": "male"}),
    ("change your voice to female", "voice_gender", None, {"gender": "female"}),
    ("talk to me in a woman's voice", "voice_gender", None, {"gender": "female"}),
    ("speak in a man's voice please", "voice_gender", None, {"gender": "male"}),
    ("i want a girl voice da", "voice_gender", None, {"gender": "female"}),
    ("male voice", "voice_gender", None, {"gender": "male"}),
    ("change your voice", "voice_gender", None, {"gender": None}),
    # Voice modes (more phrasings in test_mode_fastpath.py)
    ("switch to monster mode", "mode_switch", None, {"mode": "monster"}),
    ("what mode are you in", "mode_query", None, {}),
    ("launch VS Code", "open_app", "apps.launch", {"name": "vscode"}),
    ("Hey Santro, open Visual Studio Code please", "open_app", "apps.launch", {"name": "vscode"}),
    ("can you open spotify?", "open_app", "apps.launch", {"name": "spotify"}),
    ("fire up the terminal", "open_app", "apps.launch", {"name": "terminal"}),
    ("open blender", "open_app", "apps.launch", {"name": "blender"}),
    ("close chrome", "close_app", "apps.close", {"name": "chrome"}),
    ("quit spotify", "close_app", "apps.close", {"name": "spotify"}),
    ("open github.com", "open_url", "apps.open_url", {"url": "https://github.com"}),
    (
        "go to https://news.ycombinator.com/",
        "open_url",
        "apps.open_url",
        {"url": "https://news.ycombinator.com/"},
    ),
    ("volume to 40", "volume_set", "media.volume_set", {"level": 40}),
    ("set the volume to 75%", "volume_set", "media.volume_set", {"level": 75}),
    ("volume 20 percent", "volume_set", "media.volume_set", {"level": 20}),
    ("turn the volume to max", "volume_set", "media.volume_set", {"level": 100}),
    ("volume up", "volume_up", "media.volume_change", {"delta": 10}),
    ("louder", "volume_up", "media.volume_change", {"delta": 10}),
    ("turn it up", "volume_up", "media.volume_change", {"delta": 10}),
    ("turn the music down", "volume_down", "media.volume_change", {"delta": -10}),
    ("lower the volume", "volume_down", "media.volume_change", {"delta": -10}),
    ("mute", "mute_audio", "media.mute", {"on": True}),
    ("mute the sound", "mute_audio", "media.mute", {"on": True}),
    ("unmute", "unmute_audio", "media.mute", {"on": False}),
    ("pause", "media_pause", "media.play_pause", {}),
    ("pause music", "media_pause", "media.play_pause", {}),
    ("stop the music", "media_pause", "media.play_pause", {}),
    ("resume", "media_play", "media.play_pause", {}),
    ("play music", "media_play", "media.play_pause", {}),
    ("next song", "media_next", "media.next", {}),
    ("skip this track", "media_next", "media.next", {}),
    ("previous track", "media_previous", "media.previous", {}),
    ("play the last song", "media_previous", "media.previous", {}),
    ("what's the time", "time", None, {}),
    ("What time is it?", "time", None, {}),
    ("tell me the time", "time", None, {}),
    ("what's the date", "date", None, {}),
    ("what is today's date", "date", None, {}),
    ("what day is it", "day", None, {}),
    ("add buy milk to my todos", "add_todo", "notes.todo_add", {"text": "buy milk"}),
    ("add call mom to my to-do list", "add_todo", "notes.todo_add", {"text": "call mom"}),
    ("todo: renew passport", "add_todo", "notes.todo_add", {"text": "renew passport"}),
    ("add a task pay rent", "add_todo", "notes.todo_add", {"text": "pay rent"}),
    ("what's on my todo list", "list_todos", "notes.todo_list", {}),
    ("show me my todos", "list_todos", "notes.todo_list", {}),
    (
        "take a note: the wifi password is on the fridge",
        "take_note",
        "notes.create",
        {"body": "the wifi password is on the fridge"},
    ),
    (
        "note that the meeting moved to 4",
        "take_note",
        "notes.create",
        {"body": "the meeting moved to 4"},
    ),
    ("lock the screen", "lock_screen", "apps.lock_screen", {}),
    ("lock my computer", "lock_screen", "apps.lock_screen", {}),
    ("show desktop", "show_desktop", "apps.show_desktop", {}),
    ("minimize all windows", "show_desktop", "apps.show_desktop", {}),
    ("hello", "greeting", None, {}),
    ("good morning santro", "greeting", None, {}),
    ("thanks", "thanks", None, {}),
    ("thank you so much", "thanks", None, {}),
    ("stop", "stop_speaking", None, {}),
    ("shut up", "stop_speaking", None, {}),
    ("mute yourself", "voice_mute", None, {}),
    ("stop listening", "voice_mute", None, {}),
    ("never mind", "cancel", None, {}),
    ("forget it", "cancel", None, {}),
    ("are you there", "presence", None, {}),
    # Found on Santheesh's PC (voice): the wake word is often in the transcript
    ("Hey Jarvis, what time is it?", "time", None, {}),
    ("Jarvis, what time is it?", "time", None, {}),
    ("vis, what time is it?", "time", None, {}),
    ("hey jarvis open notepad", "open_app", "apps.launch", {"name": "notepad"}),
    ("hey santro, set the volume to 30", "volume_set", "media.volume_set", {"level": 30}),
    # Found on Santheesh's PC (Telegram): needs no model
    ("What is the current time", "time", None, {}),
    ("what's the exact time now", "time", None, {}),
    ("current time please", "time", None, {}),
    ("What time", "time", None, {}),
    ("time now", "time", None, {}),
    ("what is the current date", "date", None, {}),
    ("what date is it today", "date", None, {}),
    # C10 golden-eval findings: Indian-English particles, focus, start, volume, help, titles
    ("open vs code da", "open_app", "apps.launch", {"name": "vscode"}),
    ("santro, play next song", "media_next", "media.next", {}),
    ("thanks da", "thanks", None, {}),
    ("close chrome pa", "close_app", "apps.close", {"name": "chrome"}),
    ("start Spotify", "open_app", "apps.launch", {"name": "spotify"}),
    ("switch to Chrome", "focus_app", "apps.focus", {"name": "chrome"}),
    ("bring Visual Studio Code to front", "focus_app", "apps.focus", {"name": "vscode"}),
    ("go back to the terminal window", "focus_app", "apps.focus", {"name": "terminal"}),
    ("what is the system volume", "volume_get", "media.volume_get", {}),
    ("how loud is it", "volume_get", "media.volume_get", {}),
    ("what can you help me with", "help", None, {}),
    (
        "make a note titled ideas about build a small garden",
        "take_note",
        "notes.create",
        {"title": "ideas", "body": "build a small garden"},
    ),
    (
        "take a note called groceries: milk, eggs",
        "take_note",
        "notes.create",
        {"title": "groceries", "body": "milk, eggs"},
    ),
]

NEGATIVES = [
    "remind me to call mom at 5pm",  # has a time: the agent schedules it
    "remind me to pay rent tomorrow",
    "open the file report.pdf in my downloads",
    "close the issue #12 on acme/app",
    "play despacito on spotify",
    "open the file report.pdf",
    "open my notes about the trip",
    "play some jazz from the 60s",
    "what failed in my last CI run?",
    "close the github issue about the router",
    "run the tests",
    "volume 140",
    "add",
    "summarise my emails from today",
    "what time is my meeting tomorrow",
    "remind me to call mom at 6",
    "open the latest pull request",
    "x" * 300,
    "open vs code\nand then close it",
    "",
    # Look like app commands, but aren't (C10)
    "open the project website",
    "open the company site",
    "start a timer for 10 minutes",
    "switch to dark mode",
    "start the morning brief",
    # Mentions a voice, but isn't asking Santro to change its own
    "what does a female voice sound like",
    "record my voice",
    "change the voice of the narrator in my story to female",
    "remind me to submit assignment tomorrow",
]


@pytest.mark.parametrize(("text", "name", "tool", "args"), CASES)
def test_intents(text: str, name: str, tool: str | None, args: dict[str, Any]) -> None:
    intent = FP.match(text, SETTINGS)
    assert intent is not None, text
    assert intent.name == name
    assert intent.tool == tool
    for key, value in args.items():
        assert intent.args.get(key) == value, (text, key)
    for key, value in args.items():
        assert intent.args[key] == value
    if intent.tool is None and intent.internal is None:
        assert intent.reply, "template intents need a reply"


@pytest.mark.parametrize("text", NEGATIVES)
def test_not_fast(text: str) -> None:
    assert FP.match(text, SETTINGS) is None


def test_every_intent_is_covered() -> None:
    assert len(INTENT_NAMES) >= 25
    assert {c[1] for c in CASES} == set(INTENT_NAMES)
    used_tools = {c[2] for c in CASES if c[2]}
    assert used_tools <= set(FAST_PATH_TOOLS)
    assert set(FAST_PATH_TOOLS) <= used_tools


def test_templates() -> None:
    time = FP.match("what's the time", SETTINGS)
    assert (
        time is not None
        and time.reply.startswith("It's ")
        and ("AM" in time.reply or "PM" in time.reply)
    )
    greeting = FP.match("hi", SETTINGS)
    assert greeting is not None and "Santheesh" in greeting.reply
    opening = FP.match("open vs code", SETTINGS)
    assert opening is not None and opening.reply == "Opening VS Code."


def test_volume_and_help_replies() -> None:
    volume = FP.match("what's the volume", SETTINGS)
    assert volume is not None and volume.formatter is not None
    assert volume.formatter('{"level": 42}') == "The volume is at 42%."
    assert volume.formatter("garbage") == "I couldn't read the volume."
    help_intent = FP.match("what can you do", SETTINGS)
    assert help_intent is not None and "asks you first" in help_intent.reply


def test_normalize_and_apps() -> None:
    assert normalize("Hey Santro, could you please Open VS Code for me!") == "open vs code"
    assert canonical_app("Visual Studio Code") == ("vscode", "VS Code")
    assert canonical_app("my files") is None
    assert canonical_app("a b c d e") is None


@pytest.mark.parametrize(
    ("content", "expected"),
    [
        ('["buy milk", "call mom"]', "You have 2 todos: buy milk, call mom."),
        (
            '{"items": [{"text": "pay rent", "done": false}, {"text": "x", "done": true}]}',
            "You have one todo: pay rent.",
        ),
        ("- [ ] one\n- [ ] two\n", "You have 2 todos: one, two."),
        ("[]", "Your todo list is empty."),
        (
            str([f"t{i}" for i in range(7)]).replace("'", '"'),
            "You have 7 todos: t0, t1, t2, t3, t4, and 2 more.",
        ),
    ],
)
def test_format_todos(content: str, expected: str) -> None:
    assert format_todos(content) == expected
