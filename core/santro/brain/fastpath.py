"""Fast path: regex intents answered without an LLM (target < 300 ms end to end).

Each intent either calls one tool through the normal audited path or answers from a template.
Tool names here are the contract between the fast path and the tool servers (``apps``, ``media``,
``notes`` are Codex-owned; see ``AGENTS.md`` → "Fast-path tool names").
"""

from __future__ import annotations

import re
from collections.abc import Callable, Collection
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from santro.api.schemas import Settings

# ----------------------------------------------------------------------------- tool names

FAST_PATH_TOOLS: dict[str, str] = {
    "apps.launch": "Open an application. Args: {name: canonical app id, e.g. 'vscode'}",
    "apps.close": "Close an application. Args: {name}",
    "apps.focus": "Bring an open application's window to the front. Args: {name}",
    "apps.open_url": "Open a URL in the default browser. Args: {url}",
    "apps.lock_screen": "Lock the computer. Args: {}",
    "apps.show_desktop": "Minimise all windows / show the desktop. Args: {}",
    "media.volume_set": "Set output volume. Args: {level: 0..100}",
    "media.volume_change": "Change output volume. Args: {delta: -100..100}",
    "media.mute": "Mute or unmute system audio. Args: {on: bool}",
    "media.volume_get": "Read the output volume. Args: {}",
    "media.play_pause": "Toggle media playback. Args: {}",
    "media.next": "Next track. Args: {}",
    "media.previous": "Previous track. Args: {}",
    "notes.todo_add": "Append an item to todos.md. Args: {text}",
    "notes.todo_list": "List open todos. Args: {}",
    "notes.create": "Create a markdown note. Args: {title, body}",
}

# canonical id → display name; aliases map spoken names to ids
APPS: dict[str, str] = {
    "vscode": "VS Code",
    "chrome": "Chrome",
    "firefox": "Firefox",
    "edge": "Edge",
    "spotify": "Spotify",
    "terminal": "the terminal",
    "explorer": "File Explorer",
    "finder": "Finder",
    "notepad": "Notepad",
    "calculator": "Calculator",
    "discord": "Discord",
    "slack": "Slack",
    "whatsapp": "WhatsApp",
    "telegram": "Telegram",
    "word": "Word",
    "excel": "Excel",
    "powerpoint": "PowerPoint",
    "outlook": "Outlook",
    "settings": "Settings",
    "obsidian": "Obsidian",
    "zoom": "Zoom",
    "teams": "Teams",
}
APP_ALIASES: dict[str, str] = {
    "vs code": "vscode",
    "vscode": "vscode",
    "code": "vscode",
    "visual studio code": "vscode",
    "google chrome": "chrome",
    "chrome": "chrome",
    "browser": "chrome",
    "firefox": "firefox",
    "mozilla firefox": "firefox",
    "edge": "edge",
    "microsoft edge": "edge",
    "spotify": "spotify",
    "music": "spotify",
    "terminal": "terminal",
    "the terminal": "terminal",
    "command prompt": "terminal",
    "cmd": "terminal",
    "powershell": "terminal",
    "file explorer": "explorer",
    "explorer": "explorer",
    "files": "explorer",
    "finder": "finder",
    "notepad": "notepad",
    "calculator": "calculator",
    "calc": "calculator",
    "discord": "discord",
    "slack": "slack",
    "whatsapp": "whatsapp",
    "telegram": "telegram",
    "word": "word",
    "microsoft word": "word",
    "excel": "excel",
    "microsoft excel": "excel",
    "powerpoint": "powerpoint",
    "outlook": "outlook",
    "settings": "settings",
    "system settings": "settings",
    "obsidian": "obsidian",
    "zoom": "zoom",
    "teams": "teams",
    "microsoft teams": "teams",
}

# Words that mean "this is not an app", so the request needs the agent instead.
NOT_AN_APP = re.compile(
    r"\b(file|files in|folder|document|doc|email|mail|issue|pr|pull request|ticket|link|tab|"
    r"note|notes|my|the last|latest|repo|repository|calendar|event|meeting|report|pdf|website|"
    r"site|web\s?page|page|homepage)\b"
)


def canonical_app(spoken: str) -> tuple[str, str] | None:
    """``"visual studio code"`` → ``("vscode", "VS Code")``; unknown names pass through."""
    name = " ".join(spoken.lower().split()).removesuffix(" app").strip()
    if not name or NOT_AN_APP.search(name):
        return None
    canonical = APP_ALIASES.get(name)
    if canonical is not None:
        return canonical, APPS[canonical]
    if len(name.split()) > 3:
        return None
    slug = re.sub(r"[^a-z0-9]+", "", name)
    return (slug, spoken.strip().title()) if slug else None


# ----------------------------------------------------------------------------- intents


@dataclass(frozen=True, slots=True)
class Intent:
    name: str
    tool: str | None = None
    args: dict[str, Any] = field(default_factory=dict)
    reply: str = ""
    """Reply on success (template answers have no tool)."""
    failure: str = "I couldn't do that"
    """Prefix for the reply when the tool fails or isn't installed."""
    internal: str | None = None
    """Non-tool side effect the brain performs: ``stop_speaking`` | ``voice_mute`` |
    ``voice_gender`` (``args["gender"]``: ``female``, ``male`` or ``None`` = the other one) |
    ``mode_switch`` (``args["mode"]``: a mode id, a custom name, or ``None`` = the next one) |
    ``mode_query``."""
    formatter: Callable[[str], str] | None = None
    """Builds the reply from the tool's result (e.g. list todos, the volume level)."""
    vars: dict[str, str] = field(default_factory=dict)
    """Values for the voice mode's wording of ``reply`` (``santro/modes/lines.toml``)."""


Matcher = Callable[[re.Match[str], Settings], Intent | None]

# The wake word often lands in the transcript too ("Hey Jarvis, what time is it?", or a
# clipped "…vis, what time is it?"): "jarvis" is the stand-in until "hey santro" is trained.
_LEADING = re.compile(
    r"^(?:(?:hey|hi|ok|okay)\s+)?(?:(?:santro|j?arvis|vis)[,!.]?\s+)?(?:please\s+)?"
    r"(?:(?:can|could|would|will)\s+you\s+(?:please\s+)?)?"
)
# Trailing courtesy words and Indian-English particles ("open vs code da", "thanks pa").
_TRAILING = re.compile(
    r"(?:\s+(?:please|pls|plz|for me|now|thanks|thank you|da|di|pa|ma|na|yaar|bro|machi|"
    r"boss|ji))+$"
)


def normalize(text: str) -> str:
    t = text.strip().lower()
    t = t.replace("’", "'").replace("“", '"').replace("”", '"')
    t = re.sub(r"[.!?]+$", "", t).strip()
    t = re.sub(r"\s+", " ", t)
    t = _LEADING.sub("", t, count=1)
    t = _TRAILING.sub("", t)
    return t.strip(" ,")


def _now(settings: Settings) -> datetime:
    return datetime.now(ZoneInfo(settings.user.timezone))


def _clock(now: datetime) -> str:
    return now.strftime("%I:%M %p").lstrip("0")


def _url(raw: str) -> str:
    return raw if re.match(r"^https?://", raw) else f"https://{raw}"


def _open_url(m: re.Match[str], _s: Settings) -> Intent:
    url = _url(m["url"])
    return Intent(
        "open_url",
        "apps.open_url",
        {"url": url},
        f"Opening {m['url']}.",
        "I couldn't open that link",
        vars={"url": m["url"]},
    )


def _open_app(m: re.Match[str], _s: Settings) -> Intent | None:
    app = canonical_app(m["app"])
    if app is None:
        return None
    ident, display = app
    return Intent(
        "open_app",
        "apps.launch",
        {"name": ident},
        f"Opening {display}.",
        f"I couldn't open {display}",
        vars={"app": display},
    )


def known_app(spoken: str) -> tuple[str, str] | None:
    """Only apps in the alias table (for verbs like "start" or "switch to" that often mean
    something else: "start a timer", "switch to dark mode")."""
    name = " ".join(spoken.lower().split()).removesuffix(" app").strip()
    canonical = APP_ALIASES.get(name)
    return (canonical, APPS[canonical]) if canonical is not None else None


def _start_known_app(m: re.Match[str], _s: Settings) -> Intent | None:
    app = known_app(m["app"])
    if app is None:
        return None
    ident, display = app
    return Intent(
        "open_app",
        "apps.launch",
        {"name": ident},
        f"Opening {display}.",
        f"I couldn't open {display}",
        vars={"app": display},
    )


def _focus_app(m: re.Match[str], _s: Settings) -> Intent | None:
    app = known_app(m["app"])
    if app is None:
        return None
    ident, display = app
    return Intent(
        "focus_app",
        "apps.focus",
        {"name": ident},
        f"Switching to {display}.",
        f"I couldn't switch to {display}",
        vars={"app": display},
    )


def format_volume(content: str) -> str:
    """Speakable ``media.volume_get`` result (``{"level": 40}``)."""
    import json

    try:
        level = int(json.loads(content)["level"])
    except (ValueError, KeyError, TypeError):
        return "I couldn't read the volume."
    return f"The volume is at {level}%."


def format_todos(content: str) -> str:
    """Speakable summary of a ``notes.todo_list`` result (JSON list or plain lines)."""
    import json

    items: list[str] = []
    try:
        data = json.loads(content)
    except (json.JSONDecodeError, TypeError):
        items = [line.strip("-*[] ").strip() for line in content.splitlines() if line.strip()]
    else:
        if isinstance(data, dict):
            data = data.get("items") or data.get("todos") or []
        if isinstance(data, list):
            for item in data:
                if isinstance(item, str):
                    items.append(item)
                elif isinstance(item, dict) and not item.get("done"):
                    items.append(str(item.get("text") or item.get("title") or ""))
    items = [i for i in items if i]
    if not items:
        return "Your todo list is empty."
    if len(items) == 1:
        return f"You have one todo: {items[0]}."
    shown = ", ".join(items[:5])
    more = f", and {len(items) - 5} more" if len(items) > 5 else ""
    return f"You have {len(items)} todos: {shown}{more}."


def _close_app(m: re.Match[str], _s: Settings) -> Intent | None:
    app = canonical_app(m["app"])
    if app is None:
        return None
    ident, display = app
    return Intent(
        "close_app",
        "apps.close",
        {"name": ident},
        f"Closing {display}.",
        f"I couldn't close {display}",
        vars={"app": display},
    )


def _volume_set(m: re.Match[str], _s: Settings) -> Intent | None:
    raw = m["n"]
    named = {"max": 100, "maximum": 100, "full": 100, "min": 0, "minimum": 0, "zero": 0}
    level = named.get(raw)
    if level is None:
        level = int(raw)
    if not 0 <= level <= 100:
        return None
    return Intent(
        "volume_set",
        "media.volume_set",
        {"level": level},
        f"Volume set to {level}%.",
        "I couldn't change the volume",
        vars={"level": str(level)},
    )


def _fixed(intent: Intent) -> Matcher:
    def matcher(_m: re.Match[str], _s: Settings) -> Intent:
        return intent

    return matcher


def _time(_m: re.Match[str], s: Settings) -> Intent:
    clock = _clock(_now(s))
    return Intent("time", reply=f"It's {clock}.", vars={"time": clock})


def _date(_m: re.Match[str], s: Settings) -> Intent:
    now = _now(s)
    return Intent("date", reply=f"It's {now.strftime('%A')}, {now.day} {now.strftime('%B %Y')}.")


def _day(_m: re.Match[str], s: Settings) -> Intent:
    return Intent("day", reply=f"It's {_now(s).strftime('%A')}.")


def _group(m: re.Match[str], *names: str) -> str:
    groups = m.groupdict()
    return next((groups[n] for n in names if groups.get(n)), "") or ""


def _add_todo(m: re.Match[str], _s: Settings) -> Intent | None:
    text = _group(m, "text", "text2").strip(" \"'")
    if not text:
        return None
    return Intent(
        "add_todo",
        "notes.todo_add",
        {"text": text},
        f"Added “{text}” to your todos.",
        "I couldn't add that to your todos",
        vars={"text": text},
    )


def _take_note(m: re.Match[str], _s: Settings) -> Intent | None:
    text = m["text"].strip(" \"'")
    if not text:
        return None
    # "make a note titled ideas about build a small garden" / "called groceries: milk, eggs"
    named = re.match(
        r"^(?:titled|called|named)\s+(?P<title>.+?)(?:\s*:\s*|\s+(?:about|saying|that says|"
        r"with)\s+)(?P<body>.+)$",
        text,
    )
    if named:
        title, body = named["title"].strip(" \"'"), named["body"].strip(" \"'")
    else:
        title, body = " ".join(text.split()[:6]), text
    return Intent(
        "take_note",
        "notes.create",
        {"title": title, "body": body},
        "Noted.",
        "I couldn't save that note",
    )


def _greeting(_m: re.Match[str], s: Settings) -> Intent:
    hour = _now(s).hour
    part = "morning" if 5 <= hour < 12 else "afternoon" if 12 <= hour < 18 else "evening"
    return Intent(
        "greeting",
        reply=f"Good {part}, {s.user.name}. What can I do for you?",
        vars={"part": part, "name": s.user.name},
    )


APP = r"(?P<app>[a-z0-9][\w .+&-]{0,40}?)"
_WHEN = (
    r"\b(?:at|in|on|by|before|after|every|tomorrow|tonight|today|later|next|morning|afternoon|"
    r"evening|noon|midnight|monday|tuesday|wednesday|thursday|friday|saturday|sunday|\d)\b"
)
_GENDER_WORDS = {
    "female": "female", "woman": "female", "girl": "female", "lady": "female",
    "male": "male", "man": "male", "boy": "male", "guy": "male",
}  # fmt: skip
_G = r"(?P<g>female|male|woman|man|girl|boy|lady|guy)(?:'?s)?"


# Voice modes. Synonyms map to the built-in ids; "X mode" with a switching verb also accepts a
# custom mode's id, but only if that mode exists (so "switch to dark mode" goes to the agent).
_MODE_WORDS = {
    "monster": "monster", "beast": "monster", "hype": "monster", "power": "monster",
    "light": "light", "sweet": "light", "soft": "light", "cute": "light", "gentle": "light",
    "normal": "normal", "default": "normal", "regular": "normal", "standard": "normal",
    "work": "work", "office": "work", "professional": "work", "focus": "work", "business": "work",
}  # fmt: skip
_M = (
    r"(?P<m>monster|beast|hype|power|light|sweet|soft|cute|gentle|normal|default|regular|"
    r"standard|work|office|professional|focus|business)"
)
_SWITCH = (
    r"(?:switch\s+(?:to|into)|change\s+(?:to|into)|go\s+(?:to|into)|turn\s+on|activate|enable|"
    r"enter|start|use|put\s+on|put\s+yourself\s+in|get\s+into|let's\s+(?:go|do)|i\s+want)"
)
# Tanglish: "monster mode on da", "work mode podu", "normal mode ku maaru"
_TANGLISH = r"(?:\s+(?:on|podu|pannu|aagu|maaru|ku\s+maaru|ku\s+po|kku\s+maaru|please|now))*"


def _mode_switch_normal_words(_m: re.Match[str], _s: Settings) -> Intent:
    return Intent("mode_switch", args={"mode": "normal"}, internal="mode_switch")


def _mode_switch(m: re.Match[str], _s: Settings) -> Intent:
    word = m.groupdict().get("m") or m.groupdict().get("custom")
    mode = _MODE_WORDS.get(word, word) if word else None
    return Intent("mode_switch", args={"mode": mode}, internal="mode_switch")


def _voice_gender(m: re.Match[str], _s: Settings) -> Intent:
    word = m.groupdict().get("g")
    gender = _GENDER_WORDS[word] if word else None
    return Intent("voice_gender", args={"gender": gender}, internal="voice_gender")


HELP_REPLY = (
    "I can open and switch apps, control music and volume, take notes and todos, search the web, "
    "work with your files, GitHub, Gmail and Calendar, brief you each morning, and speak in a "
    "male or female voice. "
    "Anything that changes something important asks you first."
)

_RULES: list[tuple[str, Matcher]] = [
    (
        r"^(?:open|go to|visit|browse to)\s+(?P<url>(?:https?://)?[\w-]+(?:\.[\w-]+)+(?:/\S*)?)$",
        _open_url,
    ),
    (
        rf"^(?:open(?:\s+up)?|launch|start\s+up|fire\s+up|bring\s+up|load)\s+(?:the\s+)?{APP}"
        r"(?:\s+app)?$",
        _open_app,
    ),
    (rf"^start\s+(?:the\s+)?{APP}(?:\s+app)?$", _start_known_app),
    (
        rf"^(?:switch\s+to|focus(?:\s+on)?|go\s+back\s+to)\s+(?:the\s+)?{APP}(?:\s+app)?"
        r"(?:\s+window)?$",
        _focus_app,
    ),
    (rf"^bring\s+(?:the\s+)?{APP}(?:\s+app)?\s+to\s+(?:the\s+)?front$", _focus_app),
    (rf"^(?:close|quit|exit|kill)\s+(?:the\s+)?{APP}(?:\s+app)?$", _close_app),
    (
        r"^(?:what(?:'s| is)\s+(?:the\s+)?(?:current\s+|system\s+)?volume(?:\s+(?:level|now|at))?|"
        r"how\s+loud\s+is\s+it|current\s+volume)$",
        _fixed(
            Intent(
                "volume_get",
                "media.volume_get",
                {},
                "",
                "I couldn't read the volume",
                formatter=format_volume,
            )
        ),
    ),
    (
        r"^(?:set\s+(?:the\s+)?|turn\s+(?:the\s+)?|change\s+(?:the\s+)?|put\s+(?:the\s+)?)?volume\s+"
        r"(?:to\s+|at\s+|on\s+)?"
        r"(?P<n>\d{1,3}|max|maximum|full|min|minimum|zero)\s*(?:%|percent)?$",
        _volume_set,
    ),
    (
        r"^(?:volume\s+up|louder|turn\s+(?:it|the\s+volume|the\s+sound|the\s+music)\s+up|"
        r"(?:increase|raise)\s+(?:the\s+)?volume)(?:\s+(?:a\s+(?:bit|little)|a\s+notch|slightly))?$",
        _fixed(
            Intent(
                "volume_up",
                "media.volume_change",
                {"delta": 10},
                "Turning it up.",
                "I couldn't change the volume",
            )
        ),
    ),
    (
        r"^(?:volume\s+down|quieter|softer|turn\s+(?:it|the\s+volume|the\s+sound|the\s+music)\s+"
        r"down|(?:decrease|lower|reduce)\s+(?:the\s+)?volume)"
        r"(?:\s+(?:a\s+(?:bit|little)|a\s+notch|slightly))?$",
        _fixed(
            Intent(
                "volume_down",
                "media.volume_change",
                {"delta": -10},
                "Turning it down.",
                "I couldn't change the volume",
            )
        ),
    ),
    (
        r"^(?:mute|mute\s+(?:the\s+)?(?:sound|audio|volume|speakers?|computer|pc))$",
        _fixed(
            Intent("mute_audio", "media.mute", {"on": True}, "Muted.", "I couldn't mute the audio")
        ),
    ),
    (
        r"^(?:unmute|unmute\s+(?:the\s+)?(?:sound|audio|volume|speakers?|computer|pc))$",
        _fixed(
            Intent(
                "unmute_audio",
                "media.mute",
                {"on": False},
                "Unmuted.",
                "I couldn't unmute the audio",
            )
        ),
    ),
    (
        r"^(?:pause|pause\s+(?:the\s+)?(?:music|song|track|playback|video|spotify|it)|"
        r"stop\s+(?:the\s+)?(?:music|song|playback))$",
        _fixed(
            Intent("media_pause", "media.play_pause", {}, "Paused.", "I couldn't pause playback")
        ),
    ),
    (
        r"^(?:play|resume|unpause|continue)(?:\s+(?:the\s+)?(?:music|song|track|playback|video|"
        r"spotify|playing))?$",
        _fixed(
            Intent("media_play", "media.play_pause", {}, "Resuming.", "I couldn't resume playback")
        ),
    ),
    (
        r"^(?:next|skip)(?:\s+(?:this\s+)?(?:song|track))?$|^(?:play\s+(?:the\s+)?)?next\s+"
        r"(?:song|track)$",
        _fixed(Intent("media_next", "media.next", {}, "Skipping.", "I couldn't skip the track")),
    ),
    (
        r"^(?:previous|prev)(?:\s+(?:song|track))?$|^(?:play\s+(?:the\s+)?|go\s+back\s+(?:a|one)\s+|"
        r"go\s+back\s+to\s+the\s+)?(?:previous|last)\s+(?:song|track)$|^go\s+back\s+(?:a|one)\s+"
        r"(?:song|track)$",
        _fixed(
            Intent(
                "media_previous", "media.previous", {}, "Going back.", "I couldn't go back a track"
            )
        ),
    ),
    (
        r"^(?:what(?:'s| is)\s+the\s+(?:current\s+|exact\s+)?time|what\s+time\s+is\s+it|"
        r"(?:tell\s+me\s+)?the\s+(?:current\s+|exact\s+)?time|time|(?:current|exact)\s+time|"
        r"what\s+time\s+it\s+is|what\s+time|time\s+now)(?:\s+(?:now|right now|here))?$",
        _time,
    ),
    (
        r"^(?:what(?:'s| is)\s+(?:the\s+(?:current\s+)?date|today's\s+date|the\s+date\s+today)|"
        r"what\s+date\s+is\s+it(?:\s+today)?|today's\s+date|(?:current\s+)?date|"
        r"what(?:'s| is)\s+today)$",
        _date,
    ),
    (
        r"^what\s+day\s+(?:is\s+(?:it|today)|is\s+it\s+today|of\s+the\s+week\s+is\s+it"
        r"(?:\s+today)?)$",
        _day,
    ),
    (
        r"^add\s+(?P<text>.+?)\s+to\s+(?:my\s+|the\s+)?(?:todos?|to-dos?|to\s+dos?|tasks?)"
        r"(?:\s+list)?$|^(?:add\s+(?:a\s+)?(?:todo|to-do|task)|new\s+(?:todo|task)|todo)"
        r"[:,]?\s+(?P<text2>.+)$",
        _add_todo,
    ),
    # "remind me to X" is a todo only without a time ("…at 5", "…tomorrow"): those need the agent.
    (rf"^remind\s+me\s+to\s+(?!.*{_WHEN})(?P<text>.+)$", _add_todo),
    (
        r"^(?:what(?:'s| is)\s+on\s+my\s+(?:todo|to-do|to\s+do)\s+list|show\s+(?:me\s+)?my\s+"
        r"(?:todos|to-dos|tasks|todo\s+list)|list\s+my\s+(?:todos|tasks)|(?:what\s+are\s+)?my\s+"
        r"(?:todos|tasks)|read\s+(?:me\s+)?my\s+(?:todos|todo\s+list))$",
        _fixed(
            Intent(
                "list_todos",
                "notes.todo_list",
                {},
                "",
                "I couldn't read your todos",
                formatter=format_todos,
            )
        ),
    ),
    (
        r"^(?:take\s+a\s+note|make\s+a\s+note|note\s+that|note\s+down|jot\s+down|write\s+down)"
        r"[:,]?\s+(?P<text>.+)$",
        _take_note,
    ),
    (
        r"^(?:lock\s+(?:the\s+|my\s+)?(?:screen|computer|pc|laptop))$",
        _fixed(
            Intent(
                "lock_screen",
                "apps.lock_screen",
                {},
                "Locking the screen.",
                "I couldn't lock the screen",
            )
        ),
    ),
    (
        r"^(?:show\s+(?:the\s+|my\s+)?desktop|minimi[sz]e\s+(?:all|everything)(?:\s+windows)?)$",
        _fixed(
            Intent(
                "show_desktop", "apps.show_desktop", {}, "Done.", "I couldn't minimise the windows"
            )
        ),
    ),
    (
        r"^(?:hi|hello|hey|hey there|hiya|yo|good\s+(?:morning|afternoon|evening))(?:\s+santro)?$",
        _greeting,
    ),
    (
        r"^(?:thanks|thank\s+you|thank\s+you\s+so\s+much|thanks\s+a\s+lot|cheers|ty)(?:\s+santro)?$",
        _fixed(Intent("thanks", reply="Anytime.")),
    ),
    (
        r"^(?:stop|stop\s+talking|be\s+quiet|quiet|shut\s+up|enough|silence|that's\s+enough|"
        r"stop\s+speaking)$",
        _fixed(Intent("stop_speaking", reply="", internal="stop_speaking")),
    ),
    (
        r"^(?:mute\s+yourself|stop\s+listening|go\s+to\s+sleep|don't\s+listen|mute\s+santro|"
        r"mute\s+the\s+mic(?:rophone)?)$",
        _fixed(
            Intent("voice_mute", reply="Going quiet. Unmute me in the app.", internal="voice_mute")
        ),
    ),
    (
        r"^(?:never\s*mind|cancel(?:\s+that)?|forget\s+it|nothing|no\s+thanks)$",
        _fixed(Intent("cancel", reply="Okay.")),
    ),
    (
        rf"^(?:use|switch\s+to|change\s+to|try|give\s+me|i\s+want|i\s+prefer)\s+"
        rf"(?:a\s+|the\s+|your\s+)?{_G}\s+voice$",
        _voice_gender,
    ),
    (
        rf"^(?:change|switch|set)\s+(?:your|the)\s+voice\s+to\s+(?:a\s+)?{_G}(?:\s+voice|\s+one)?$",
        _voice_gender,
    ),
    (
        rf"^(?:speak|talk|reply|answer)\s+(?:to\s+me\s+)?(?:in|with)\s+(?:a\s+)?{_G}\s+voice$",
        _voice_gender,
    ),
    (rf"^{_G}\s+voice$", _voice_gender),
    (rf"^(?:{_SWITCH}\s+)?(?:the\s+|your\s+)?{_M}\s+mode{_TANGLISH}$", _mode_switch),
    (rf"^{_M}\s+mode\s+(?:on|activate|activated|engaged)$", _mode_switch),
    (r"^(?:be|get|go)\s+(?:a\s+)?(?P<m>monster|beast)$", _mode_switch),
    (r"^(?:be|get)\s+(?P<m>sweet|soft|cute|gentle)(?:\s+(?:to\s+me|now))?$", _mode_switch),
    (r"^be\s+(?:more\s+)?(?P<m>professional|normal)$", _mode_switch),
    (r"^(?:back\s+to|go\s+back\s+to|return\s+to)\s+(?P<m>normal)(?:\s+mode)?$", _mode_switch),
    (r"^(?:act|talk|speak)\s+(?P<m>normal|normally)$", _mode_switch_normal_words),
    (
        rf"^{_SWITCH}\s+(?:the\s+)?(?P<custom>[a-z][a-z0-9_-]{{1,31}})\s+mode{_TANGLISH}$",
        _mode_switch,
    ),
    (
        r"^(?:next\s+mode|change\s+(?:your\s+|the\s+)?mode|switch\s+(?:your\s+|the\s+)?mode|"
        r"cycle\s+(?:the\s+)?modes?|mode\s+(?:maathu|change))$",
        _mode_switch,
    ),
    (
        r"^(?:what|which)(?:'s|\s+is)?\s+(?:mode\s+(?:are\s+you\s+in|is\s+(?:on|active))|"
        r"(?:your|the)\s+(?:current\s+)?mode)$|^(?:what|which)\s+mode(?:\s+are\s+you)?(?:\s+in)?$|"
        r"^(?:current|active)\s+mode$|^(?:enna|endha)\s+mode$",
        _fixed(Intent("mode_query", internal="mode_query")),
    ),
    (r"^(?:change|switch)\s+(?:your|the)\s+voice$", _voice_gender),
    (r"^(?:are\s+you\s+there|you\s+there|santro)$", _fixed(Intent("presence", reply="I'm here."))),
    (
        r"^(?:what\s+can\s+you\s+(?:do|help\s+(?:me\s+)?with)|help|what\s+do\s+you\s+do|"
        r"how\s+can\s+you\s+help(?:\s+me)?)$",
        _fixed(Intent("help", reply=HELP_REPLY)),
    ),
]


_COMPILED: list[tuple[re.Pattern[str], Matcher]] = [(re.compile(p), fn) for p, fn in _RULES]

INTENT_NAMES: tuple[str, ...] = (
    "open_url", "open_app", "close_app", "volume_set", "volume_up", "volume_down", "mute_audio",
    "unmute_audio", "media_pause", "media_play", "media_next", "media_previous", "time", "date",
    "day", "add_todo", "list_todos", "take_note", "lock_screen", "show_desktop", "greeting",
    "thanks", "stop_speaking", "voice_mute", "cancel", "presence", "focus_app", "volume_get",
    "help", "voice_gender", "mode_switch", "mode_query",
)  # fmt: skip


_BUILTIN_MODES = frozenset(_MODE_WORDS.values())


class FastPath:
    """``match()`` returns an :class:`Intent` or ``None`` (→ router / agent).

    ``known_modes`` lists the mode ids that exist (built-in and custom), for "switch to X mode".
    """

    def __init__(self, known_modes: Callable[[], Collection[str]] | None = None) -> None:
        self._known_modes = known_modes

    def _unknown_mode(self, intent: Intent) -> bool:
        mode = intent.args.get("mode") if intent.internal == "mode_switch" else None
        if mode is None or mode in _BUILTIN_MODES:
            return False
        return self._known_modes is None or mode not in self._known_modes()

    def match(self, text: str, settings: Settings) -> Intent | None:
        if len(text) > 200 or "\n" in text.strip():
            return None
        normalized = normalize(text)
        if not normalized:
            return None
        for pattern, matcher in _COMPILED:
            m = pattern.match(normalized)
            if m is not None:
                intent = matcher(m, settings)
                if intent is not None and not self._unknown_mode(intent):
                    return intent
        return None
