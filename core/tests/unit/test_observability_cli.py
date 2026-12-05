from __future__ import annotations

import json
import logging
import tomllib
from pathlib import Path

import pytest
import structlog
from sqlalchemy import select

from santro.__main__ import main
from santro.config.paths import SantroPaths
from santro.observability import TraceRecorder, bind_run, configure_logging, unbind_run
from santro.observability.logging import REDACTED, redact_secrets
from santro.storage import open_database
from santro.storage.models import TraceRow


def test_redaction() -> None:
    event = redact_secrets(
        None,
        "info",
        {
            "event": "x",
            # pragma: allowlist nextline secret
            "api_key": "sk-123",
            "headers": {"Authorization": "Bearer abc", "accept": "json"},
            "body": "y" * 500,
            "short_body": "hello",
            "items": [{"password": "p"}],
        },
    )
    assert event["api_key"] == REDACTED
    assert event["headers"] == {"Authorization": REDACTED, "accept": "json"}
    assert event["body"] == "<500 chars>"
    assert event["short_body"] == "hello"
    assert event["items"] == [{"password": REDACTED}]


def test_json_log_file_with_bound_context(paths: SantroPaths) -> None:
    configure_logging(paths.logs, level="info", console=False)
    try:
        bind_run(run_id="run_1", session_id="ses_1")
        structlog.get_logger("test").info("hello", token="secret-value", n=1)
        unbind_run()
        structlog.get_logger("test").info("after")
        for handler in logging.getLogger().handlers:
            handler.flush()
        lines = [json.loads(line) for line in (paths.logs / "santro.log").read_text().splitlines()]
    finally:
        configure_logging(None, console=False)
    first = next(line for line in lines if line["event"] == "hello")
    assert first["run_id"] == "run_1" and first["session_id"] == "ses_1"
    assert first["token"] == REDACTED and first["level"] == "info"
    assert first["timestamp"].endswith("Z")
    second = next(line for line in lines if line["event"] == "after")
    assert "run_id" not in second


async def test_trace_spans_persist(paths: SantroPaths) -> None:
    db = await open_database(paths.db)
    recorder = TraceRecorder(db)
    try:
        async with recorder.span("llm", "chat", run_id="run_1", model="qwen3:8b") as span:
            span.prompt_tokens, span.completion_tokens = 120, 30
        with pytest.raises(RuntimeError):
            async with recorder.span("tool", "fs.read"):
                raise RuntimeError("boom")
        async with db.session() as s:
            rows = [r[0] for r in (await s.exec(select(TraceRow).order_by(TraceRow.created_at)))]  # type: ignore[call-overload,arg-type]
    finally:
        await db.close()
    assert [(r.kind, r.name, r.ok) for r in rows] == [
        ("llm", "chat", True),
        ("tool", "fs.read", False),
    ]
    assert rows[0].prompt_tokens == 120 and rows[0].model == "qwen3:8b"
    assert rows[1].error_code == "RuntimeError"
    assert all(r.latency_ms >= 0 and r.id.startswith("trc_") for r in rows)


def test_cli_init(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["init"]) == 0
    out = capsys.readouterr().out
    assert "Profile     : lite" in out
    assert (tmp_path / "auth_token").exists() and (tmp_path / "santro.db").exists()
    assert tomllib.loads((tmp_path / "santro.toml").read_text())["user"]["name"]
    assert main(["init"]) == 0, "init is idempotent"
    configure_logging(None, console=False)


def test_cli_init_reports_bad_config(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (tmp_path / "santro.toml").write_text("[voice]\nsensitivity = 9\n")
    assert main(["init"]) == 2
    assert "voice.sensitivity" in capsys.readouterr().err
    configure_logging(None, console=False)


def test_cli_paths_and_help(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["paths"]) == 0
    assert "auth_token" in capsys.readouterr().out
    assert main(["--help"]) == 0
    assert "serve" in capsys.readouterr().out
    assert main(["--version"]) == 0
    assert "contract" in capsys.readouterr().out
    assert main(["no-such-command"]) == 2


def test_console_tracebacks_are_plain_and_never_show_locals(
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure_logging(None, level="info", console=True)
    try:

        def fail(api_token: str) -> None:
            raise RuntimeError("boom")

        secret = "-".join(["sk", "secret", "in", "a", "local"])  # not in any source line
        try:
            fail(secret)
        except RuntimeError:
            structlog.get_logger("test").exception("it.failed")
    finally:
        configure_logging(None, console=False)
    err = capsys.readouterr().err
    assert "RuntimeError: boom" in err and "Traceback" in err
    assert "sk-secret-in-a-local" not in err, "locals must not be rendered"


def test_websocket_tokens_never_reach_the_console_or_the_log_file(paths: SantroPaths) -> None:
    """uvicorn logs the WebSocket path with its query string (``?token=…``): every handler
    Santro installs masks it, whoever logged the record."""
    import io

    from santro.observability.logging import RedactQuerySecrets

    secret = "".join(["c68b1dcc", "92ffc884"])
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.addFilter(RedactQuerySecrets())
    logger = logging.getLogger("test.uvicorn-like")
    logger.addHandler(handler)
    logger.propagate = False
    try:
        logger.warning(
            '%s - "WebSocket %s" [accepted]',
            "127.0.0.1:50333",
            f"/api/v1/events?token={secret}&x=1",
        )
    finally:
        logger.removeHandler(handler)
    assert secret not in stream.getvalue()
    assert "/api/v1/events?token=***&x=1" in stream.getvalue()

    configure_logging(paths.logs, level="info", console=True)
    try:
        handlers = logging.getLogger().handlers
        assert len(handlers) == 2, "the log file and the console"
        for installed in handlers:
            assert any(isinstance(f, RedactQuerySecrets) for f in installed.filters), installed
    finally:
        configure_logging(None, console=False)


def test_init_writes_this_pcs_time_zone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import tzlocal

    import santro.__main__ as cli

    monkeypatch.setenv("SANTRO_HOME", str(tmp_path))
    monkeypatch.setattr(tzlocal, "get_localzone_name", lambda: "Asia/Kolkata")
    assert main(["init"]) == 0
    assert 'timezone = "Asia/Kolkata"' in (tmp_path / "santro.toml").read_text()

    monkeypatch.setattr(tzlocal, "get_localzone_name", lambda: "Not/AZone")
    assert cli.local_timezone() == "UTC"
    monkeypatch.setattr(tzlocal, "get_localzone_name", lambda: "Etc/UTC")
    assert cli.local_timezone() == "UTC"
