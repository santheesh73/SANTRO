"""``google`` tool server: Gmail and Google Calendar for the account signed in with
``santro auth google`` (refresh token in the keyring).

Emails and calendar entries are written by other people, so reading them is
``untrusted_output``. A draft stays in the user's Drafts folder (``safe``); sending mail and
creating events reach other people (``write``).
"""

from __future__ import annotations

from datetime import date, datetime, timedelta

from pydantic import Field

from santro.tools.integrations.google import (
    Email,
    EmailSummary,
    Event,
    Google,
    Sent,
    day_range,
    parse_when,
    user_zone,
)
from santro.tools.sdk import Tier, ToolContext, ToolError, ToolServer

server = ToolServer("google")


def _client(ctx: ToolContext) -> Google:
    return Google.from_keyring(ctx.http)


# ----------------------------------------------------------------------------- Gmail


@server.tool(
    tier=Tier.READ,
    description="Search Gmail with Gmail search syntax (e.g. 'from:anna is:unread newer_than:7d') "
    "and return sender, subject, date and snippet.",
    untrusted_output=True,
)
async def search_email(
    ctx: ToolContext,
    query: str = Field("in:inbox", max_length=500),
    limit: int = Field(10, ge=1, le=25),
) -> list[EmailSummary]:
    return await _client(ctx).search_emails(query, limit)


@server.tool(
    tier=Tier.READ,
    description="Read one email (by the id search_email returned): headers and plain-text body.",
    untrusted_output=True,
)
async def read_email(
    ctx: ToolContext, id: str, max_chars: int = Field(20_000, ge=500, le=100_000)
) -> Email:
    return await _client(ctx).read_email(id, max_chars)


@server.tool(
    tier=Tier.SAFE,
    description="Save an email as a draft in Gmail (nothing is sent); set reply_to to an email "
    "id to reply in its thread.",
)
async def draft_email(
    ctx: ToolContext,
    to: list[str] = Field(min_length=1, max_length=50),
    subject: str = Field(max_length=500),
    body: str = Field(max_length=100_000),
    cc: list[str] | None = None,
    reply_to: str | None = None,
) -> Sent:
    return await _client(ctx).draft_email(to, subject, body, cc, reply_to)


@server.tool(
    tier=Tier.WRITE,
    description="Send an email from the user's Gmail; set reply_to to an email id to reply in "
    "its thread.",
)
async def send_email(
    ctx: ToolContext,
    to: list[str] = Field(min_length=1, max_length=50),
    subject: str = Field(max_length=500),
    body: str = Field(max_length=100_000),
    cc: list[str] | None = None,
    reply_to: str | None = None,
) -> Sent:
    return await _client(ctx).send_email(to, subject, body, cc, reply_to)


# ----------------------------------------------------------------------------- Calendar


@server.tool(
    tier=Tier.READ,
    description="List calendar events from start (ISO date or date-time, default now) for the "
    "next `days` days.",
    untrusted_output=True,
)
async def list_events(
    ctx: ToolContext,
    start: str | None = None,
    days: int = Field(1, ge=1, le=31),
    limit: int = Field(20, ge=1, le=100),
) -> list[Event]:
    zone = user_zone(ctx.settings.user.timezone)
    begin = parse_when(start, zone) if start else datetime.now(zone)
    first, last = day_range(begin, days, zone)
    return await _client(ctx).list_events(first, last, limit)


@server.tool(
    tier=Tier.WRITE,
    description="Create a calendar event (ISO date for all-day, or date-time in the user's time "
    "zone); attendees get an invitation.",
)
async def create_event(
    ctx: ToolContext,
    title: str = Field(min_length=1, max_length=500),
    start: str = Field(min_length=10, max_length=40),
    end: str | None = None,
    location: str | None = Field(None, max_length=500),
    description: str | None = Field(None, max_length=8000),
    attendees: list[str] | None = Field(None, max_length=50),
) -> Event:
    timezone = ctx.settings.user.timezone
    zone = user_zone(timezone)
    first = parse_when(start, zone)
    if end:
        last = parse_when(end, zone)
    elif isinstance(first, datetime):
        last = first + timedelta(hours=1)
    else:
        last = first + timedelta(days=1)
    if isinstance(first, datetime) != isinstance(last, datetime):
        raise ToolError("invalid_args", "start and end must both be dates or both date-times")
    if _key(last) <= _key(first):
        raise ToolError("invalid_args", "The event must end after it starts")
    return await _client(ctx).create_event(
        title=title,
        start=first,
        end=last,
        timezone=timezone,
        location=location,
        description=description,
        attendees=attendees,
    )


def _key(value: datetime | date) -> float:
    if isinstance(value, datetime):
        return value.timestamp()
    return datetime.combine(value, datetime.min.time()).timestamp()


if __name__ == "__main__":
    server.run()
