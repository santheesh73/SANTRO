"""``santro auth``: GitHub token and Google installed-app sign-in, keyring-only storage."""

from __future__ import annotations

import json
import threading
import urllib.request
from collections.abc import Iterator
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlparse

import pytest
import respx

from santro.config.secrets import GITHUB_TOKEN, GOOGLE_OAUTH, KeyringSecrets
from santro.tools.integrations import auth
from santro.tools.integrations.google import (
    AUTH_URL,
    GMAIL,
    REVOKE_URL,
    SCOPES,
    TOKEN_URL,
    Google,
    load_client_secrets,
)
from tests.conftest import MemoryKeyring


class Terminal:
    def __init__(self, typed: str = "") -> None:
        self.lines: list[str] = []
        self.typed = typed
        self.opened: list[str] = []

    def io(self, browser: object = None) -> auth.AuthIO:
        return auth.AuthIO(
            out=self.lines.append,
            secret_prompt=lambda _prompt: self.typed,
            open_browser=browser or self.opened.append,
        )

    @property
    def text(self) -> str:
        return "\n".join(self.lines)


@pytest.fixture(autouse=True)
def _fresh_cache() -> Iterator[None]:
    Google._access_cache.clear()
    yield
    Google._access_cache.clear()


# ----------------------------------------------------------------------------- GitHub


async def test_github_login_validates_then_stores(memory_keyring: MemoryKeyring) -> None:
    term = Terminal(typed="  ghp_good  ")
    with respx.mock() as api:
        route = api.get("https://api.github.com/user").respond(
            json={"login": "santheesh73"}, headers={"X-OAuth-Scopes": "repo, workflow"}
        )
        assert await auth.github_login(term.io()) == 0
    assert route.calls.last.request.headers["Authorization"] == "Bearer ghp_good"
    assert KeyringSecrets().get(GITHUB_TOKEN) == "ghp_good"
    assert "connected as santheesh73 (repo, workflow)" in term.text
    assert "ghp_good" not in term.text, "the token is never echoed"


async def test_github_bad_token_is_not_stored() -> None:
    term = Terminal(typed="ghp_bad")
    with respx.mock() as api:
        api.get("https://api.github.com/user").respond(401, json={"message": "Bad credentials"})
        assert await auth.github_login(term.io()) == 1
    assert KeyringSecrets().get(GITHUB_TOKEN) is None
    assert await auth.github_login(Terminal(typed="").io()) == 2


# ----------------------------------------------------------------------------- Google


def client_file(tmp_path: Path, kind: str = "installed") -> Path:
    path = tmp_path / "client_secret.json"
    path.write_text(json.dumps({kind: {"client_id": "cid.apps", "client_secret": "cs"}}))
    return path


def fake_browser(*, tamper_state: bool = False, deny: bool = False) -> object:
    """Plays the user's browser: checks the consent URL, then follows Google's redirect."""

    def open_url(url: str) -> None:
        assert url.startswith(AUTH_URL)
        query = {k: v[0] for k, v in parse_qs(urlparse(url).query).items()}
        assert query["code_challenge_method"] == "S256" and len(query["code_challenge"]) == 43
        assert query["access_type"] == "offline" and query["scope"] == " ".join(SCOPES)
        assert query["redirect_uri"].startswith("http://127.0.0.1:")
        answer = {"state": "forged" if tamper_state else query["state"]}
        answer.update({"error": "access_denied"} if deny else {"code": "auth-code"})

        def follow() -> None:
            target = query["redirect_uri"] + "?" + urlencode(answer)
            direct = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            direct.open(target, timeout=5).read()  # loopback only, never via a proxy

        threading.Thread(target=follow, daemon=True).start()

    return open_url


async def test_google_login_full_flow(tmp_path: Path) -> None:
    term = Terminal()
    with respx.mock() as api:
        exchange = api.post(TOKEN_URL).respond(
            json={
                "access_token": "ya29.A",
                "expires_in": 3600,
                "refresh_token": "1//refresh",
                "scope": " ".join(SCOPES),
            }
        )
        api.get(f"{GMAIL}/profile").respond(json={"emailAddress": "me@example.com"})
        code = await auth.google_login(term.io(fake_browser()), client_file(tmp_path))
    assert code == 0, term.text
    form = parse_qs(exchange.calls[0].request.content.decode())
    assert form["grant_type"] == ["authorization_code"] and form["code"] == ["auth-code"]
    assert len(form["code_verifier"][0]) >= 43
    stored = KeyringSecrets().get_json(GOOGLE_OAUTH)
    assert stored is not None
    assert (stored["refresh_token"], stored["account"], stored["client_id"]) == (
        "1//refresh",
        "me@example.com",
        "cid.apps",
    )
    assert "ya29" not in json.dumps(stored), "access tokens are never persisted"
    assert "connected as me@example.com" in term.text


@pytest.mark.parametrize(("tamper", "deny"), [(True, False), (False, True)])
async def test_google_login_rejects_forged_or_denied(
    tmp_path: Path, tamper: bool, deny: bool
) -> None:
    with respx.mock(assert_all_called=False):
        browser = fake_browser(tamper_state=tamper, deny=deny)
        code = await auth.google_login(Terminal().io(browser), client_file(tmp_path))
    assert code == 1
    assert KeyringSecrets().get_json(GOOGLE_OAUTH) is None


async def test_google_login_needs_a_desktop_client(tmp_path: Path) -> None:
    term = Terminal()
    assert await auth.google_login(term.io()) == 2
    assert "Desktop app" in term.text
    with pytest.raises(ValueError, match="Desktop app"):
        load_client_secrets(client_file(tmp_path, kind="web"))


async def test_status_and_logout() -> None:
    secrets = KeyringSecrets()
    secrets.set(GITHUB_TOKEN, "ghp_x")
    secrets.set_json(
        GOOGLE_OAUTH,
        {"client_id": "c", "client_secret": "s", "refresh_token": "r", "account": "me@x.com"},
    )
    term = Terminal()
    with respx.mock() as api:
        api.get("https://api.github.com/user").respond(401)
        api.post(TOKEN_URL).respond(json={"access_token": "a", "expires_in": 3600})
        api.get(f"{GMAIL}/profile").respond(json={"emailAddress": "me@x.com"})
        assert await auth.status(term.io()) == 1, "a broken GitHub token fails the check"
    assert "github : BROKEN" in term.text and "google : connected as me@x.com" in term.text

    with respx.mock() as api:
        revoked = api.post(REVOKE_URL).respond(200)
        assert await auth.logout(term.io(), "google") == 0
        assert revoked.called
    assert await auth.logout(term.io(), "github") == 0
    assert secrets.get(GITHUB_TOKEN) is None and secrets.get(GOOGLE_OAUTH) is None

    term = Terminal()
    assert await auth.status(term.io()) == 0
    assert "github : not connected" in term.text and "google : not connected" in term.text
