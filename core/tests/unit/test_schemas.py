from __future__ import annotations

import json
import typing
from datetime import UTC, datetime, timedelta, timezone

import pytest
from pydantic import ValidationError

from santro.api.schemas import (
    ERROR_HTTP_STATUS,
    EVENT_ADAPTER,
    EVENT_TYPES,
    Action,
    ApiError,
    MessageCreate,
    MessageMeta,
    Settings,
    SettingsPatch,
    format_ts,
    host_allowed,
    new_id,
    parse_event,
)
from santro.api.schemas import events as ev
from santro.api.schemas.models import ErrorCode
from santro.config.profiles import PROFILE_MODELS


def test_timestamps_are_utc_millis_with_z() -> None:
    ist = timezone(timedelta(hours=5, minutes=30))
    assert format_ts(datetime(2026, 11, 22, 18, 50, 5, 120_999, tzinfo=ist)) == (
        "2026-11-22T13:20:05.120Z"
    )
    assert format_ts(datetime(2026, 1, 1)) == "2026-01-01T00:00:00.000Z"  # naive → UTC


def test_ids_are_prefixed_ulids() -> None:
    first, second = new_id("ses"), new_id("ses")
    assert first.startswith("ses_") and len(first) == 4 + 26
    assert first != second


def test_error_codes_map_to_contract_statuses() -> None:
    codes = set(typing.get_args(ErrorCode))
    assert set(ERROR_HTTP_STATUS) == codes
    assert ERROR_HTTP_STATUS["cancelled"] == 499 and ERROR_HTTP_STATUS["permission"] == 403


def test_api_error_omits_absent_details() -> None:
    assert ApiError(code="internal", message="x").model_dump() == {
        "code": "internal",
        "message": "x",
    }
    assert ApiError(code="internal", message="x", details={"a": 1}).model_dump()["details"] == {
        "a": 1
    }


def test_message_meta_drops_absent_keys_and_keeps_extras() -> None:
    assert MessageMeta().model_dump() == {}
    meta = MessageMeta.model_validate({"route": "fast", "latency_ms": 12})
    assert meta.model_dump() == {"route": "fast", "latency_ms": 12}
    with pytest.raises(ValidationError):
        MessageMeta.model_validate({"route": "teleport"})


def test_message_create_route_override() -> None:
    assert MessageCreate(content="x").route_override() is None
    assert MessageCreate(content="x", mode="auto").route_override() is None
    assert MessageCreate(content="x", mode="cloud").route_override() == "cloud"


def test_action_summary_limit() -> None:
    base = {
        "id": "act_1",
        "run_id": None,
        "session_id": None,
        "tool": "a.b",
        "args": {},
        "tier": "read",
        "untrusted_origin": False,
        "status": "succeeded",
        "started_at": datetime.now(UTC),
        "finished_at": None,
        "duration_ms": None,
        "error": None,
    }
    Action.model_validate({**base, "result_summary": "x" * 280})
    with pytest.raises(ValidationError):
        Action.model_validate({**base, "result_summary": "x" * 281})


def test_contract_models_reject_unknown_keys() -> None:
    with pytest.raises(ValidationError):
        SettingsPatch.model_validate({"voice": {"volume": 3}})


def test_settings_validators() -> None:
    base = {"profile": "lite", "models": PROFILE_MODELS["lite"].model_dump()}
    Settings.model_validate({**base, "user": {"timezone": "Asia/Kolkata"}})
    for bad in (
        {"user": {"timezone": "Nowhere/Land"}},
        {"quiet_hours": {"start": "7am"}},
        {"voice": {"sensitivity": -0.1}},
        {"voice": {"wakeword": "hey_jarvis"}},
        {"cloud": {"use_for": ["chitchat"]}},
    ):
        with pytest.raises(ValidationError):
            Settings.model_validate({**base, **bad})


def test_every_event_type_is_in_the_union() -> None:
    schema = EVENT_ADAPTER.json_schema()
    mapping = schema["discriminator"]["mapping"]
    assert sorted(mapping) == sorted(EVENT_TYPES)
    assert len(EVENT_TYPES) == 20


def test_event_round_trip_and_envelope() -> None:
    event = ev.AgentStepEvent(
        session_id="ses_1",
        data=ev.AgentStepData(run_id="run_1", step_id=new_id("stp"), kind="plan", text="t"),
    )
    raw = json.loads(event.model_dump_json())
    assert set(raw) == {"v", "id", "type", "ts", "session_id", "data"}
    assert raw["v"] == 1 and raw["id"].startswith("evt_") and raw["ts"].endswith("Z")
    parsed = parse_event(json.dumps(raw))
    assert isinstance(parsed, ev.AgentStepEvent) and parsed.data.text == "t"
    assert ev.PongEvent().model_dump()["data"] == {}


def test_parse_event_rejects_unknown_type() -> None:
    with pytest.raises(ValidationError):
        parse_event(
            json.dumps(
                {
                    "v": 1,
                    "id": "evt_x",
                    "type": "nope",
                    "ts": "2026-01-01T00:00:00Z",
                    "session_id": None,
                    "data": {},
                }
            )
        )


def test_voice_level_bounds() -> None:
    with pytest.raises(ValidationError):
        ev.VoiceLevelData(rms=1.5, source="mic")


@pytest.mark.parametrize(
    ("host", "allowed"),
    [
        ("127.0.0.1:7777", True),
        ("localhost", True),
        ("LOCALHOST:1420", True),
        ("[::1]:7777", True),
        ("[::1]", True),
        (None, False),
        ("", False),
        ("evil.example", False),
        ("127.0.0.1.evil.example:7777", False),
        ("localhost.evil.example", False),
        ("0.0.0.0:7777", False),
        ("[::1", False),
        ("::1", False),  # an IPv6 Host must be bracketed
    ],
)
def test_host_allowed(host: str | None, allowed: bool) -> None:
    assert host_allowed(host) is allowed
