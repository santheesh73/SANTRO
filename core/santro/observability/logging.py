"""Structured logging: JSON lines to ``SANTRO_HOME/logs/santro.log`` (rotated), optional console.

Secrets are redacted by key name and long free-text fields (email bodies, prompts) are reduced to
their length, so logs are safe to attach to a bug report.
"""

from __future__ import annotations

import logging
import logging.handlers
import re
import sys
from collections.abc import MutableMapping
from pathlib import Path
from typing import Any

import structlog
from structlog.typing import EventDict, Processor, WrappedLogger

LOG_FILE_NAME = "santro.log"
LOG_MAX_BYTES = 5 * 1024 * 1024
LOG_BACKUPS = 5
REDACTED = "***"

_SECRET_KEY = re.compile(
    r"(token|secret|password|passwd|api[_-]?key|authorization|cookie|credential|private[_-]?key)",
    re.IGNORECASE,
)
_FREE_TEXT_KEYS = frozenset({"body", "email_body", "prompt", "content", "preview", "html"})
_FREE_TEXT_LIMIT = 200


def _scrub(value: Any, depth: int = 0) -> Any:
    if depth > 4:
        return value
    if isinstance(value, MutableMapping):
        return {k: _scrub_item(str(k), v, depth + 1) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [_scrub(v, depth + 1) for v in value]
    return value


def _scrub_item(key: str, value: Any, depth: int) -> Any:
    if _SECRET_KEY.search(key):
        return REDACTED
    if key in _FREE_TEXT_KEYS and isinstance(value, str) and len(value) > _FREE_TEXT_LIMIT:
        return f"<{len(value)} chars>"
    return _scrub(value, depth)


def redact_secrets(_logger: WrappedLogger, _method: str, event_dict: EventDict) -> EventDict:
    """structlog processor: mask secret-looking keys and truncate free-text fields."""
    for key in list(event_dict):
        if key in ("event", "timestamp", "level", "logger"):
            continue
        event_dict[key] = _scrub_item(key, event_dict[key], 0)
    return event_dict


# ``token=…`` in a URL (the WebSocket's ``?token=`` from contract §5), as uvicorn logs it.
_QUERY_TOKEN = re.compile(r"(?i)\b(token|access_token|api[_-]?key)=[^&\s\"']+")


def redact_text(text: str) -> str:
    """Mask ``token=…`` style secrets in free text (URLs in log lines)."""
    return _QUERY_TOKEN.sub(lambda m: f"{m.group(1)}={REDACTED}", text)


class RedactQuerySecrets(logging.Filter):
    """Scrubs every record a handler writes, including other libraries' (uvicorn logs the
    WebSocket path with its query string, which carries the token)."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str):
            message = record.getMessage()
            cleaned = redact_text(message)
            if cleaned != message:
                record.msg, record.args = cleaned, None
        return True


def _shared_processors() -> list[Processor]:
    return [
        structlog.contextvars.merge_contextvars,
        structlog.stdlib.add_logger_name,
        structlog.stdlib.add_log_level,
        structlog.processors.TimeStamper(fmt="iso", utc=True),
        redact_secrets,
    ]


def configure_logging(logs_dir: Path | None, *, level: str = "info", console: bool = True) -> None:
    """Configure stdlib logging + structlog once per process (safe to call again)."""
    numeric_level = logging.getLevelName(level.upper())
    if not isinstance(numeric_level, int):
        numeric_level = logging.INFO
    shared = _shared_processors()

    root = logging.getLogger()
    for handler in list(root.handlers):
        root.removeHandler(handler)
        handler.close()
    root.setLevel(numeric_level)

    if logs_dir is not None:
        logs_dir.mkdir(parents=True, exist_ok=True)
        file_handler = logging.handlers.RotatingFileHandler(
            logs_dir / LOG_FILE_NAME,
            maxBytes=LOG_MAX_BYTES,
            backupCount=LOG_BACKUPS,
            encoding="utf-8",
        )
        file_handler.setFormatter(
            structlog.stdlib.ProcessorFormatter(
                foreign_pre_chain=shared,
                processors=[
                    structlog.stdlib.ProcessorFormatter.remove_processors_meta,
                    structlog.processors.format_exc_info,
                    structlog.processors.JSONRenderer(),
                ],
            )
        )
        file_handler.addFilter(RedactQuerySecrets())
        root.addHandler(file_handler)

    if console:
        console_handler = logging.StreamHandler(sys.stderr)
        console_handler.setFormatter(
            structlog.stdlib.ProcessorFormatter(
                foreign_pre_chain=shared,
                processors=[
                    structlog.stdlib.ProcessorFormatter.remove_processors_meta,
                    # Plain tracebacks: Rich's default prints every local variable, which takes
                    # seconds on the event loop and can print secrets (tokens) to the console.
                    structlog.dev.ConsoleRenderer(
                        colors=sys.stderr.isatty(),
                        exception_formatter=structlog.dev.plain_traceback,
                    ),
                ],
            )
        )
        console_handler.addFilter(RedactQuerySecrets())
        root.addHandler(console_handler)

    # Keep noisy libraries quiet unless debugging.
    for noisy in ("httpx", "httpcore", "aiosqlite", "sqlalchemy.engine", "alembic"):
        logging.getLogger(noisy).setLevel(max(numeric_level, logging.WARNING))

    structlog.configure(
        processors=[*shared, structlog.stdlib.ProcessorFormatter.wrap_for_formatter],
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.stdlib.BoundLogger,
        cache_logger_on_first_use=True,
    )


def bind_run(*, run_id: str | None = None, session_id: str | None = None) -> None:
    """Bind ``run_id``/``session_id`` to every log line in the current task."""
    values = {k: v for k, v in {"run_id": run_id, "session_id": session_id}.items() if v}
    structlog.contextvars.bind_contextvars(**values)


def unbind_run() -> None:
    structlog.contextvars.unbind_contextvars("run_id", "session_id")
