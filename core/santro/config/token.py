"""The local API token (contract §0/§1): ``SANTRO_HOME/auth_token``, 32 random bytes as hex."""

from __future__ import annotations

import hmac
import os
import secrets
from pathlib import Path

import structlog

TOKEN_BYTES = 32
MIN_TOKEN_LENGTH = 32

log = structlog.get_logger(__name__)


def read_token(path: Path) -> str | None:
    """Return the stored token, or ``None`` if the file is missing or empty."""
    try:
        token = path.read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        return None
    return token or None


def write_token(path: Path, token: str) -> None:
    """Write ``token`` readable by the owner only (``chmod 600``; best effort on Windows)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(token + "\n")
    tmp.replace(path)
    path.chmod(0o600)


def ensure_token(path: Path) -> str:
    """Return the core's token, creating a fresh one on first start.

    A token shorter than 32 characters (e.g. the mock server's ``dev-token``) is replaced, so
    the real core never runs with a guessable credential.
    """
    existing = read_token(path)
    if existing is not None and len(existing) >= MIN_TOKEN_LENGTH:
        return existing
    if existing is not None:
        log.warning("auth_token.weak_replaced", path=str(path))
    token = secrets.token_hex(TOKEN_BYTES)
    write_token(path, token)
    return token


def tokens_match(candidate: str | None, expected: str) -> bool:
    """Constant-time token comparison."""
    if not candidate:
        return False
    return hmac.compare_digest(candidate.encode("utf-8"), expected.encode("utf-8"))
