"""Secrets in the OS keyring (service ``santro``): Windows Credential Manager, macOS Keychain,
Secret Service on Linux. Nothing secret is ever written to ``santro.toml``, logs or the database.

Names in use:

* ``github_token`` — GitHub personal access token (``santro auth github``)
* ``google_oauth`` — JSON ``{client_id, client_secret, refresh_token, scopes, account}``
  (``santro auth google``)
* ``gemini_api_key`` — optional cloud model key
* ``telegram_token`` — the Telegram bot token (``santro auth telegram``)
"""

from __future__ import annotations

import json
from typing import Any, Protocol

import structlog

log = structlog.get_logger(__name__)

KEYRING_SERVICE = "santro"
# Keyring entry names (not secrets themselves).
GITHUB_TOKEN = "github_token"  # noqa: S105
GOOGLE_OAUTH = "google_oauth"
# pragma: allowlist nextline secret
GEMINI_API_KEY = "gemini_api_key"


class SecretsUnavailableError(Exception):
    """The keyring has no usable backend (headless Linux without Secret Service, locked…)."""


class SecretSource(Protocol):
    def get(self, name: str) -> str | None: ...


class KeyringSecrets:
    """Read, write and delete secrets. ``get`` never raises; writes raise
    :class:`SecretsUnavailableError` with a message the user can act on."""

    def get(self, name: str) -> str | None:
        try:
            import keyring

            value: str | None = keyring.get_password(KEYRING_SERVICE, name)
        except Exception:  # no backend, locked keychain …
            log.warning("keyring.unavailable", name=name)
            return None
        return value

    def get_json(self, name: str) -> dict[str, Any] | None:
        raw = self.get(name)
        if not raw:
            return None
        try:
            value = json.loads(raw)
        except json.JSONDecodeError:
            log.warning("keyring.corrupt", name=name)
            return None
        return value if isinstance(value, dict) else None

    def set(self, name: str, value: str) -> None:
        try:
            import keyring

            keyring.set_password(KEYRING_SERVICE, name, value)
        except Exception as exc:
            raise SecretsUnavailableError(_HINT) from exc

    def set_json(self, name: str, value: dict[str, Any]) -> None:
        self.set(name, json.dumps(value, separators=(",", ":")))

    def delete(self, name: str) -> bool:
        """Remove ``name``; ``False`` if it wasn't stored."""
        try:
            import keyring
            from keyring.errors import PasswordDeleteError

            try:
                keyring.delete_password(KEYRING_SERVICE, name)
            except PasswordDeleteError:
                return False
        except Exception as exc:
            raise SecretsUnavailableError(_HINT) from exc
        return True


_HINT = (
    "The OS keyring isn't available. On Linux install and unlock a Secret Service "
    "(GNOME Keyring or KWallet); on Windows and macOS it is built in."
)
