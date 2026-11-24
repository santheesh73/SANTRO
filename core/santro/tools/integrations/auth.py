"""``santro auth …``: connect, check and disconnect GitHub and Google.

Secrets are typed or fetched here and go straight into the keyring. They are never printed,
logged or written to disk. Every command makes one read-only call to prove the credential works.
"""

from __future__ import annotations

import getpass
import sys
import webbrowser
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import httpx

from santro.config.secrets import (
    GITHUB_TOKEN,
    GOOGLE_OAUTH,
    KeyringSecrets,
    SecretsUnavailableError,
)
from santro.tools.integrations.github import GitHub
from santro.tools.integrations.google import (
    Google,
    GoogleCredentials,
    authorize,
    load_client_secrets,
    revoke,
)
from santro.tools.sdk import ToolError

GITHUB_SCOPES_HINT = (
    "Create a token at https://github.com/settings/tokens — fine-grained with read access to "
    "Actions, Contents, Issues, Pull requests and Metadata (write to Issues and Pull requests "
    "to comment), or classic with the `repo` and `workflow` scopes."
)
GOOGLE_SETUP_HINT = (
    "First time? In https://console.cloud.google.com create a project, enable the Gmail API and "
    "the Google Calendar API, configure the OAuth consent screen (add yourself as a test user), "
    "create an OAuth client of type 'Desktop app' and download its JSON. Then run:\n"
    "  santro auth google --client-secrets path/to/client_secret.json"
)


@dataclass
class AuthIO:
    """Terminal I/O, replaceable in tests."""

    out: Callable[[str], object] = lambda line: sys.stdout.write(line + "\n")
    secret_prompt: Callable[[str], str] = getpass.getpass
    open_browser: Callable[[str], object] = webbrowser.open
    secrets: KeyringSecrets = field(default_factory=KeyringSecrets)

    def err(self, message: str) -> None:
        sys.stderr.write(f"error: {message}\n")


def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=30)


async def github_login(io: AuthIO, token: str | None = None) -> int:
    io.out(GITHUB_SCOPES_HINT)
    token = (token or io.secret_prompt("GitHub token (input hidden): ")).strip()
    if not token:
        io.err("no token entered")
        return 2
    async with _client() as http:
        try:
            account = await GitHub(http, token).account()
        except ToolError as exc:
            io.err(exc.message)
            return 1
    try:
        io.secrets.set(GITHUB_TOKEN, token)
    except SecretsUnavailableError as exc:
        io.err(str(exc))
        return 1
    scopes = ", ".join(account.scopes) or "fine-grained token"
    io.out(f"GitHub connected as {account.login} ({scopes}).")
    return 0


async def google_login(io: AuthIO, client_secrets: Path | None = None) -> int:
    if client_secrets is not None:
        try:
            client_id, client_secret = load_client_secrets(client_secrets)
        except ValueError as exc:
            io.err(str(exc))
            return 2
    else:
        stored = io.secrets.get_json(GOOGLE_OAUTH)
        if not stored or "client_id" not in stored:
            io.out(GOOGLE_SETUP_HINT)
            return 2
        client_id, client_secret = stored["client_id"], stored["client_secret"]

    def show(url: str) -> object:
        io.out(f"Opening your browser to sign in. If it doesn't open, visit:\n  {url}")
        return io.open_browser(url)

    async with _client() as http:
        try:
            credentials = await authorize(http, client_id, client_secret, open_browser=show)
            account = await Google(http, credentials).account()
        except (PermissionError, TimeoutError) as exc:
            io.err(str(exc))
            return 1
        except ToolError as exc:
            io.err(exc.message)
            return 1
    stored_credentials = GoogleCredentials(
        credentials.client_id,
        credentials.client_secret,
        credentials.refresh_token,
        credentials.scopes,
        account,
    )
    try:
        io.secrets.set_json(GOOGLE_OAUTH, stored_credentials.to_json())
    except SecretsUnavailableError as exc:
        io.err(str(exc))
        return 1
    io.out(f"Google connected as {account} (Gmail + Calendar).")
    return 0


async def status(io: AuthIO) -> int:
    """Check each connection with one read-only call. Exit code 1 if a stored one is broken."""
    broken = False
    async with _client() as http:
        token = io.secrets.get(GITHUB_TOKEN)
        if not token:
            io.out("github : not connected   (santro auth github)")
        else:
            try:
                account = await GitHub(http, token).account()
                io.out(f"github : connected as {account.login}")
            except ToolError as exc:
                broken = True
                io.out(f"github : BROKEN — {exc.message}")
        data = io.secrets.get_json(GOOGLE_OAUTH)
        if not data or "refresh_token" not in data:
            io.out("google : not connected   (santro auth google)")
        else:
            try:
                email = await Google(http, GoogleCredentials.from_json(data)).account()
                io.out(f"google : connected as {email}")
            except ToolError as exc:
                broken = True
                io.out(f"google : BROKEN — {exc.message}")
    return 1 if broken else 0


async def logout(io: AuthIO, service: str) -> int:
    try:
        if service == "github":
            removed = io.secrets.delete(GITHUB_TOKEN)
            io.out(
                "GitHub token removed. Also revoke it at https://github.com/settings/tokens."
                if removed
                else "GitHub wasn't connected."
            )
            return 0
        data = io.secrets.get_json(GOOGLE_OAUTH)
        if data and "refresh_token" in data:
            async with _client() as http:
                revoked = await revoke(http, GoogleCredentials.from_json(data))
            if not revoked:
                io.out("Couldn't reach Google to revoke access; removing it locally anyway.")
        removed = io.secrets.delete(GOOGLE_OAUTH)
        io.out("Google disconnected." if removed else "Google wasn't connected.")
        return 0
    except SecretsUnavailableError as exc:
        io.err(str(exc))
        return 1
