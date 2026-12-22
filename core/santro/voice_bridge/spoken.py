"""What Santro says and hears around approvals and failures, when there is no screen to look at."""

from __future__ import annotations

import re

from pydantic import JsonValue

from santro.api.schemas import ApiError, Approval

MAX_ANSWER_WORDS = 6
MAX_VALUE_CHARS = 80
MAX_DETAIL_CHARS = 200

_YES = (
    r"(?:yes|yeah|yep|yup|sure|ok|okay|of course|do it|go ahead|go for it|approved?|"
    r"approve it|confirm(?:ed)?|please do(?: it)?|absolutely|definitely|you can|"
    r"(?:send|save|run|add|create|open) (?:it|that))"
)
_ONLY_YES = re.compile(rf"{_YES}(?: {_YES})*")
_STARTS_YES = re.compile(rf"{_YES}\b")
_NO = re.compile(
    r"\b(?:no|nope|nah|not|don'?t|never|cancel|deny|reject|stop|wait|hold on|leave it)\b"
)
_URL = re.compile(r"https?://([^/\s?#]+)\S*")
_POLITE = re.compile(r"\b(?:please(?! do)|thanks|thank you|santro)\b")


def _plain(text: str) -> str:
    return " ".join(re.sub(r"[^\w' ]+", " ", text.lower().replace("’", "'")).split())


def approval_answer(text: str) -> bool | None:
    """``True`` for yes, ``False`` for no, ``None`` if the utterance is something else.

    The two are not symmetric. A yes runs something, so the whole utterance must be a yes; any
    "no", "stop" or "wait" in a short answer is a no.
    """
    words = _plain(text)
    if re.search(r"\byes or (?:a )?no\b", words):
        return None  # the question itself, picked up by the microphone
    if _NO.match(words) or (len(words.split()) <= MAX_ANSWER_WORDS and _NO.search(words)):
        return False
    answer = " ".join(_POLITE.sub(" ", words).split())
    return True if _ONLY_YES.fullmatch(answer) else None


def is_unclear_answer(text: str) -> bool:
    """Neither yes nor no, but meant as an answer ("okay, what?", "hmm"), not a new request."""
    words = _plain(text)
    return bool(_STARTS_YES.match(words)) or len(words.split()) <= 2 or "yes or no" in words


def approval_question(approval: Approval) -> str:
    """A question that says what will happen, in words that are neither a yes nor a no: the
    microphone may hear the end of it."""
    action = approval.tool.split(".", 1)[-1].replace("_", " ")
    details = _details(approval.args)
    what = f"{action.capitalize()}: {details}" if details else action.capitalize()
    return f"I need your approval. {what}. Should I?"


def _details(args: dict[str, JsonValue]) -> str:
    parts: list[str] = []
    cut = False
    for key, value in args.items():
        if value in (None, "", [], {}):
            continue
        items = value if isinstance(value, list) else [value]
        text = " ".join(" ".join(str(item) for item in items).split())
        cut = cut or bool(re.search(r"https?://\S*\?", text))
        text = _URL.sub(r"a link to \1", text)
        if len(text) > MAX_VALUE_CHARS:
            text, cut = text[:MAX_VALUE_CHARS].rsplit(" ", 1)[0], True
        parts.append(f"{key.replace('_', ' ')} {text}")
    spoken = ", ".join(parts).rstrip(".!?")
    if len(spoken) > MAX_DETAIL_CHARS:
        spoken, cut = spoken[:MAX_DETAIL_CHARS].rsplit(" ", 1)[0], True
    return f"{spoken}, and more, which is in the app" if cut else spoken


_REASONS = {
    "model_server_down": "My AI model isn't running. Start Ollama, then ask me again.",
    "model_missing": "My AI model isn't installed. The app shows the command to install it.",
    "cloud": "I can't reach the cloud model right now.",
}
_CODES = {
    "timeout": "That took too long, so I stopped. Please try again.",
    "unavailable": "Something I need for that isn't available. The details are in the app.",
    "permission": "I'm not allowed to do that.",
}


def failure_line(error: ApiError | None) -> str:
    """Why a request failed, in one short sentence that can be spoken (no links or commands)."""
    if error is None:
        return "Sorry, that didn't work."
    details = error.details if isinstance(error.details, dict) else {}
    known = _REASONS.get(str(details.get("reason"))) or _CODES.get(error.code)
    return known or "Sorry, something went wrong. The details are in the app."
