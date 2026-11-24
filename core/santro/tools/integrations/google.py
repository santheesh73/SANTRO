"""Google (Gmail + Calendar) over REST, with installed-app OAuth.

* Sign-in (``santro auth google``): the user's own "Desktop app" OAuth client (a free Google Cloud
  project), the authorization-code flow with PKCE and a one-shot loopback redirect on
  ``127.0.0.1``. Only the refresh token and the client id/secret are kept, in the keyring.
* Calls: access tokens are minted from the refresh token on demand, cached in memory only,
  and refreshed once on a 401.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import html
import json
import re
import secrets
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta, tzinfo
from email.message import EmailMessage
from email.utils import getaddresses
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any, ClassVar
from urllib.parse import parse_qs, urlencode, urlparse
from zoneinfo import ZoneInfo

import httpx
from pydantic import BaseModel

from santro.config.secrets import GOOGLE_OAUTH, KeyringSecrets
from santro.tools.sdk import ToolError

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"  # noqa: S105 - an endpoint, not a secret
REVOKE_URL = "https://oauth2.googleapis.com/revoke"
GMAIL = "https://gmail.googleapis.com/gmail/v1/users/me"
CALENDAR = "https://www.googleapis.com/calendar/v3"
SCOPES = (
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/gmail.compose",
    "https://www.googleapis.com/auth/calendar.events",
)
NOT_CONNECTED = "Google isn't connected. Run `santro auth google` to sign in."
EXPIRED = "Google sign-in expired or was revoked. Run `santro auth google` again."
_EMAIL = re.compile(r"^[^@\s<>,;]+@[^@\s<>,;]+\.[^@\s<>,;]+$")


# ----------------------------------------------------------------------------- credentials


@dataclass(frozen=True, slots=True)
class GoogleCredentials:
    client_id: str
    client_secret: str
    refresh_token: str
    scopes: tuple[str, ...] = SCOPES
    account: str | None = None

    def to_json(self) -> dict[str, Any]:
        return {
            "client_id": self.client_id,
            "client_secret": self.client_secret,
            "refresh_token": self.refresh_token,
            "scopes": list(self.scopes),
            "account": self.account,
        }

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> GoogleCredentials:
        try:
            return cls(
                client_id=str(data["client_id"]),
                client_secret=str(data["client_secret"]),
                refresh_token=str(data["refresh_token"]),
                scopes=tuple(data.get("scopes") or SCOPES),
                account=data.get("account"),
            )
        except KeyError as exc:
            raise ToolError("permission", NOT_CONNECTED) from exc

    @classmethod
    def from_keyring(cls, secrets_: KeyringSecrets | None = None) -> GoogleCredentials:
        data = (secrets_ or KeyringSecrets()).get_json(GOOGLE_OAUTH)
        if not data:
            raise ToolError("permission", NOT_CONNECTED)
        return cls.from_json(data)


def load_client_secrets(path: Path) -> tuple[str, str]:
    """``(client_id, client_secret)`` from the JSON Google Cloud Console downloads."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"Can't read {path}: {exc}") from exc
    if "installed" not in data:
        raise ValueError(
            "That isn't a Desktop app client. In Google Cloud Console create an OAuth client "
            "of type 'Desktop app' and download its JSON."
        )
    client = data["installed"]
    return str(client["client_id"]), str(client["client_secret"])


# ----------------------------------------------------------------------------- sign-in


def _pkce() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
    return verifier, challenge.rstrip(b"=").decode()


def _redirect_handler(box: dict[str, str]) -> type[BaseHTTPRequestHandler]:
    """A handler that stores the first ``?code=…``/``?error=…`` query in ``box``."""

    class Redirect(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            query = {k: v[0] for k, v in parse_qs(urlparse(self.path).query).items()}
            if "code" not in query and "error" not in query:
                self.send_response(404)
                self.end_headers()
                return
            box.update(query)
            body = (
                "<h2>Santro is connected to Google.</h2><p>You can close this tab.</p>"
                if "code" in query
                else "<h2>Sign-in was cancelled.</h2><p>You can close this tab.</p>"
            ).encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args: object) -> None:
            pass

    return Redirect


async def authorize(
    http: httpx.AsyncClient,
    client_id: str,
    client_secret: str,
    *,
    open_browser: Callable[[str], object],
    timeout_s: float = 300,
) -> GoogleCredentials:
    """Run the installed-app flow and return credentials (not yet stored)."""
    verifier, challenge = _pkce()
    state = secrets.token_urlsafe(24)
    result: dict[str, str] = {}
    httpd = HTTPServer(("127.0.0.1", 0), _redirect_handler(result))
    httpd.timeout = 0.5
    redirect_uri = f"http://127.0.0.1:{httpd.server_address[1]}/"
    url = (
        AUTH_URL
        + "?"
        + urlencode(
            {
                "client_id": client_id,
                "redirect_uri": redirect_uri,
                "response_type": "code",
                "scope": " ".join(SCOPES),
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "state": state,
                "access_type": "offline",
                "prompt": "consent",
            }
        )
    )
    stop = threading.Event()

    def serve() -> None:
        while not stop.is_set() and not result:
            httpd.handle_request()

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    try:
        await asyncio.to_thread(open_browser, url)
        deadline = time.monotonic() + timeout_s
        while not result:
            if time.monotonic() > deadline:
                raise TimeoutError("No answer from the browser within 5 minutes")
            await asyncio.sleep(0.1)
    finally:
        stop.set()
        await asyncio.to_thread(thread.join, 2)
        httpd.server_close()
    if result.get("state") != state:
        raise PermissionError("The sign-in answer didn't match this request (state mismatch)")
    if "error" in result:
        raise PermissionError(f"Google sign-in failed: {result['error']}")
    response = await http.post(
        TOKEN_URL,
        data={
            "code": result["code"],
            "client_id": client_id,
            "client_secret": client_secret,
            "code_verifier": verifier,
            "grant_type": "authorization_code",
            "redirect_uri": redirect_uri,
        },
    )
    if response.status_code != 200:
        raise PermissionError(f"Google refused the sign-in: {_oauth_error(response)}")
    tokens = response.json()
    if not tokens.get("refresh_token"):
        raise PermissionError("Google didn't return a refresh token; run the sign-in again")
    granted = tuple(str(tokens.get("scope", " ".join(SCOPES))).split())
    missing = [s for s in SCOPES if s not in granted]
    if missing:
        raise PermissionError(
            "Santro needs every requested permission; missing: " + ", ".join(missing)
        )
    return GoogleCredentials(client_id, client_secret, tokens["refresh_token"], granted)


async def revoke(http: httpx.AsyncClient, credentials: GoogleCredentials) -> bool:
    try:
        response = await http.post(REVOKE_URL, data={"token": credentials.refresh_token})
    except httpx.HTTPError:
        return False
    return response.status_code == 200


def _oauth_error(response: httpx.Response) -> str:
    try:
        data = response.json()
    except ValueError:
        return f"HTTP {response.status_code}"
    return str(data.get("error_description") or data.get("error") or response.status_code)


# ----------------------------------------------------------------------------- models


class EmailSummary(BaseModel):
    id: str
    thread_id: str
    sender: str
    subject: str
    date: str
    snippet: str
    unread: bool


class Email(EmailSummary):
    to: str
    cc: str
    body: str
    truncated: bool
    attachments: list[str]


class Sent(BaseModel):
    id: str
    thread_id: str | None
    draft_id: str | None = None


class Event(BaseModel):
    id: str
    title: str
    start: str
    end: str
    all_day: bool
    location: str | None
    organizer: str | None
    attendees: int
    url: str | None


# ----------------------------------------------------------------------------- client


class Google:
    """Gmail and Calendar calls for one signed-in account."""

    # Per process (one tool server): refresh token → (access token, expiry). Never persisted.
    _access_cache: ClassVar[dict[str, tuple[str, float]]] = {}

    def __init__(self, http: httpx.AsyncClient, credentials: GoogleCredentials) -> None:
        self._http = http
        self.credentials = credentials

    @classmethod
    def from_keyring(
        cls, http: httpx.AsyncClient, secrets_: KeyringSecrets | None = None
    ) -> Google:
        return cls(http, GoogleCredentials.from_keyring(secrets_))

    # -- plumbing ----------------------------------------------------------------------

    async def _access_token(self, *, force: bool = False) -> str:
        key = self.credentials.refresh_token
        cached = self._access_cache.get(key)
        if cached and not force and cached[1] > time.time() + 60:
            return cached[0]
        try:
            response = await self._http.post(
                TOKEN_URL,
                data={
                    "client_id": self.credentials.client_id,
                    "client_secret": self.credentials.client_secret,
                    "refresh_token": key,
                    "grant_type": "refresh_token",
                },
            )
        except httpx.TimeoutException as exc:
            raise ToolError("timeout", "Google didn't answer in time") from exc
        except httpx.HTTPError as exc:
            raise ToolError("unavailable", "Can't reach Google (offline?)") from exc
        if response.status_code in (400, 401):
            raise ToolError("permission", EXPIRED)
        if response.status_code != 200:
            raise ToolError("unavailable", f"Google sign-in service error {response.status_code}")
        data = response.json()
        token = str(data["access_token"])
        self._access_cache[key] = (token, time.time() + float(data.get("expires_in", 3600)))
        return token

    async def _request(
        self,
        method: str,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
    ) -> Any:
        for attempt in (0, 1):
            token = await self._access_token(force=attempt == 1)
            try:
                response = await self._http.request(
                    method,
                    url,
                    params={k: v for k, v in (params or {}).items() if v is not None},
                    json=json_body,
                    headers={"Authorization": f"Bearer {token}"},
                )
            except httpx.TimeoutException as exc:
                raise ToolError("timeout", "Google didn't answer in time") from exc
            except httpx.HTTPError as exc:
                raise ToolError("unavailable", "Can't reach Google (offline?)") from exc
            if response.status_code == 401 and attempt == 0:
                continue  # access token revoked or expired early: refresh once
            if response.status_code >= 400:
                raise _error(response)
            return response.json() if response.content else {}
        raise ToolError("permission", EXPIRED)  # pragma: no cover - loop always returns

    async def account(self) -> str:
        return str((await self._request("GET", f"{GMAIL}/profile"))["emailAddress"])

    # -- Gmail -------------------------------------------------------------------------

    async def search_emails(self, query: str, limit: int = 10) -> list[EmailSummary]:
        listing = await self._request(
            "GET", f"{GMAIL}/messages", params={"q": query, "maxResults": limit}
        )
        ids = [m["id"] for m in listing.get("messages") or []][:limit]
        messages = await asyncio.gather(
            *(
                self._request(
                    "GET",
                    f"{GMAIL}/messages/{mid}",
                    params={
                        "format": "metadata",
                        "metadataHeaders": ["From", "Subject", "Date"],
                    },
                )
                for mid in ids
            )
        )
        return [_summary(m) for m in messages]

    async def read_email(self, message_id: str, max_chars: int = 20_000) -> Email:
        message = await self._request(
            "GET", f"{GMAIL}/messages/{_check_id(message_id)}", params={"format": "full"}
        )
        summary = _summary(message)
        headers = _headers(message)
        plain, rich, attachments = _walk(message.get("payload") or {})
        body = plain or _html_to_text(rich)
        return Email(
            **summary.model_dump(),
            to=headers.get("to", ""),
            cc=headers.get("cc", ""),
            body=body[:max_chars],
            truncated=len(body) > max_chars,
            attachments=attachments,
        )

    async def _compose(
        self,
        to: list[str],
        subject: str,
        body: str,
        cc: list[str] | None,
        reply_to: str | None,
    ) -> dict[str, Any]:
        message = EmailMessage()
        try:
            message["To"] = ", ".join(_check_addresses(to))
            if cc:
                message["Cc"] = ", ".join(_check_addresses(cc))
            message["Subject"] = subject
        except ValueError as exc:  # CR/LF in a header: refuse instead of injecting headers
            raise ToolError("invalid_args", "Subject and addresses must be on one line") from exc
        payload: dict[str, Any] = {}
        if reply_to:
            original = await self._request(
                "GET",
                f"{GMAIL}/messages/{_check_id(reply_to)}",
                params={"format": "metadata", "metadataHeaders": ["Message-ID", "References"]},
            )
            headers = _headers(original)
            if message_id := headers.get("message-id"):
                message["In-Reply-To"] = message_id
                message["References"] = f"{headers.get('references', '')} {message_id}".strip()
            payload["threadId"] = original.get("threadId")
        message.set_content(body)
        payload["raw"] = base64.urlsafe_b64encode(message.as_bytes()).decode()
        return payload

    async def draft_email(
        self,
        to: list[str],
        subject: str,
        body: str,
        cc: list[str] | None = None,
        reply_to: str | None = None,
    ) -> Sent:
        payload = await self._compose(to, subject, body, cc, reply_to)
        data = await self._request("POST", f"{GMAIL}/drafts", json_body={"message": payload})
        message = data.get("message") or {}
        return Sent(
            id=message.get("id", ""), thread_id=message.get("threadId"), draft_id=data["id"]
        )

    async def send_email(
        self,
        to: list[str],
        subject: str,
        body: str,
        cc: list[str] | None = None,
        reply_to: str | None = None,
    ) -> Sent:
        payload = await self._compose(to, subject, body, cc, reply_to)
        data = await self._request("POST", f"{GMAIL}/messages/send", json_body=payload)
        return Sent(id=data["id"], thread_id=data.get("threadId"))

    # -- Calendar ----------------------------------------------------------------------

    async def list_events(
        self, start: datetime, end: datetime, limit: int = 20, calendar: str = "primary"
    ) -> list[Event]:
        data = await self._request(
            "GET",
            f"{CALENDAR}/calendars/{calendar}/events",
            params={
                "timeMin": start.isoformat(),
                "timeMax": end.isoformat(),
                "singleEvents": "true",
                "orderBy": "startTime",
                "maxResults": limit,
            },
        )
        return [_event(e) for e in data.get("items") or [] if e.get("status") != "cancelled"]

    async def create_event(
        self,
        *,
        title: str,
        start: datetime | date,
        end: datetime | date,
        timezone: str,
        location: str | None = None,
        description: str | None = None,
        attendees: list[str] | None = None,
        calendar: str = "primary",
    ) -> Event:
        def when(value: datetime | date) -> dict[str, str]:
            if isinstance(value, datetime):
                return {"dateTime": value.isoformat(), "timeZone": timezone}
            return {"date": value.isoformat()}

        body: dict[str, Any] = {"summary": title, "start": when(start), "end": when(end)}
        if location:
            body["location"] = location
        if description:
            body["description"] = description
        if attendees:
            body["attendees"] = [{"email": a} for a in _check_addresses(attendees)]
        data = await self._request(
            "POST",
            f"{CALENDAR}/calendars/{calendar}/events",
            params={"sendUpdates": "all" if attendees else "none"},
            json_body=body,
        )
        return _event(data)


# ----------------------------------------------------------------------------- helpers


def _error(response: httpx.Response) -> ToolError:
    try:
        detail = str(response.json().get("error", {}).get("message", ""))[:240]
    except (ValueError, AttributeError):
        detail = ""
    status = response.status_code
    if status in (401, 403):
        return ToolError("permission", f"Google refused the request: {detail or status}")
    if status == 404:
        return ToolError("not_found", "Not found in Google (wrong id?)")
    if status == 400:
        return ToolError("invalid_args", f"Google rejected the request: {detail}")
    if status == 429:
        return ToolError("unavailable", "Google's rate limit was hit; try again shortly")
    return ToolError("unavailable", f"Google error {status}")


def _check_id(value: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", value):
        raise ToolError("invalid_args", f"{value!r} isn't a Gmail message id")
    return value


def _check_addresses(values: list[str]) -> list[str]:
    addresses = [addr for _, addr in getaddresses(values) if addr]
    bad = [a for a in addresses if not _EMAIL.match(a)]
    if bad or not addresses:
        raise ToolError("invalid_args", f"Not valid email addresses: {', '.join(bad) or values}")
    return values


def _headers(message: dict[str, Any]) -> dict[str, str]:
    return {
        h["name"].lower(): h["value"]
        for h in (message.get("payload") or {}).get("headers") or []
        if "name" in h and "value" in h
    }


def _summary(message: dict[str, Any]) -> EmailSummary:
    headers = _headers(message)
    return EmailSummary(
        id=message["id"],
        thread_id=message.get("threadId", ""),
        sender=headers.get("from", ""),
        subject=headers.get("subject", ""),
        date=headers.get("date", ""),
        snippet=html.unescape(message.get("snippet", "")),
        unread="UNREAD" in (message.get("labelIds") or []),
    )


def _decode(data: str) -> str:
    return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4)).decode("utf-8", "replace")


def _walk(part: dict[str, Any]) -> tuple[str, str, list[str]]:
    """(text/plain, text/html, attachment names) of a MIME tree."""
    plain, rich, attachments = "", "", []
    mime = part.get("mimeType", "")
    body = part.get("body") or {}
    if part.get("filename"):
        attachments.append(part["filename"])
    elif mime == "text/plain" and body.get("data"):
        plain = _decode(body["data"])
    elif mime == "text/html" and body.get("data"):
        rich = _decode(body["data"])
    for child in part.get("parts") or []:
        p, r, a = _walk(child)
        plain, rich = plain or p, rich or r
        attachments.extend(a)
    return plain, rich, attachments


_TAGS = re.compile(r"<(script|style)\b.*?</\1>|<[^>]+>", re.S | re.I)
_BLOCK = re.compile(r"<\s*(br|/p|/div|/tr|/li|/h\d)\b[^>]*>", re.I)


def _html_to_text(markup: str) -> str:
    text = _TAGS.sub("", _BLOCK.sub("\n", markup))
    lines = (line.strip() for line in html.unescape(text).splitlines())
    return "\n".join(line for line in lines if line)


def _event(e: dict[str, Any]) -> Event:
    start = e.get("start") or {}
    end = e.get("end") or {}
    return Event(
        id=e["id"],
        title=e.get("summary") or "(no title)",
        start=start.get("dateTime") or start.get("date") or "",
        end=end.get("dateTime") or end.get("date") or "",
        all_day="date" in start,
        location=e.get("location"),
        organizer=(e.get("organizer") or {}).get("email"),
        attendees=len(e.get("attendees") or []),
        url=e.get("htmlLink"),
    )


def user_zone(name: str) -> tzinfo:
    try:
        return ZoneInfo(name)
    except Exception:
        return UTC


def parse_when(value: str, zone: tzinfo) -> datetime | date:
    """ISO date (all-day) or date-time; a time without offset is in the user's zone."""
    value = value.strip()
    try:
        if re.fullmatch(r"\d{4}-\d\d-\d\d", value):
            return date.fromisoformat(value)
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ToolError("invalid_args", f"{value!r} isn't an ISO date or date-time") from exc
    return moment if moment.tzinfo else moment.replace(tzinfo=zone)


def day_range(start: datetime | date, days: int, zone: tzinfo) -> tuple[datetime, datetime]:
    if not isinstance(start, datetime):
        start = datetime.combine(start, datetime.min.time(), zone)
    return start, start + timedelta(days=days)
