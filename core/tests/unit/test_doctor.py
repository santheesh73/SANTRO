"""``santro doctor``: each check's ok / warn / fail and the fix it suggests."""

from __future__ import annotations

import socket
import sqlite3
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest
import respx

from santro.config import CoreEnv, SettingsStore, get_paths
from santro.observability import doctor
from santro.observability.doctor import (
    Check,
    DoctorContext,
    check_database,
    check_home,
    check_keyring,
    check_microphone,
    check_ollama,
    check_port,
    check_settings,
    render,
    run_checks,
)

OLLAMA = "http://127.0.0.1:11434"


@pytest.fixture
def ctx(tmp_path: Path) -> DoctorContext:
    paths = get_paths(tmp_path).ensure()
    return DoctorContext(paths=paths, env=CoreEnv(), settings=SettingsStore(paths).load())


async def test_home_and_settings(ctx: DoctorContext) -> None:
    assert (await check_home(ctx)).status == "ok"
    no_benchmark = await check_settings(ctx)
    assert no_benchmark.status == "warn" and "benchmark.py" in (no_benchmark.fix or "")
    ctx.paths.config_file.write_text("profile = 'warp-speed'\n", encoding="utf-8")
    broken = await check_settings(ctx)
    assert broken.status == "fail" and "santro.toml" in (broken.fix or "")


async def test_database(ctx: DoctorContext) -> None:
    assert (await check_database(ctx)).status == "warn"
    conn = sqlite3.connect(ctx.paths.db)
    conn.execute("CREATE TABLE t (n)")
    conn.commit()
    conn.close()
    assert (await check_database(ctx)).status == "ok"
    ctx.paths.db.write_bytes(b"this is not a database" * 100)
    corrupt = await check_database(ctx)
    assert corrupt.status == "fail" and "backups" in (corrupt.fix or "")


@respx.mock
async def test_ollama_and_models(ctx: DoctorContext) -> None:
    route = respx.get(f"{OLLAMA}/api/tags")
    route.mock(side_effect=httpx.ConnectError("refused"))
    down = await check_ollama(ctx)
    assert down.status == "fail" and "ollama serve" in (down.fix or "")

    route.mock(return_value=httpx.Response(200, json={"models": [{"name": "qwen3:4b"}]}))
    missing = await check_ollama(ctx)  # lite: main qwen3:4b, router rules, embed nomic
    assert missing.status == "fail" and missing.fix == "ollama pull nomic-embed-text"

    pulled = [{"name": "qwen3:4b"}, {"name": "nomic-embed-text:latest"}]
    route.mock(return_value=httpx.Response(200, json={"models": pulled}))
    ok = await check_ollama(ctx)
    assert ok.status == "ok" and "qwen3:4b" in ok.detail


async def test_keyring_probe_leaves_nothing_behind(ctx: DoctorContext) -> None:
    import keyring

    assert (await check_keyring(ctx)).status == "ok"
    assert keyring.get_password("santro", doctor.KEYRING_PROBE) is None


async def test_keyring_failure_explains_itself(
    ctx: DoctorContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    import keyring

    def refuse(*_args: object) -> None:
        raise keyring.errors.NoKeyringError("No recommended backend was available")

    monkeypatch.setattr(keyring, "set_password", refuse)
    failed = await check_keyring(ctx)
    assert failed.status == "fail" and "Secret Service" in (failed.fix or "")


@pytest.fixture
def busy_port(monkeypatch: pytest.MonkeyPatch) -> Iterator[int]:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        sock.listen()
        port = int(sock.getsockname()[1])
        monkeypatch.setattr(doctor, "CORE_PORT", port)
        yield port


async def test_port_free(ctx: DoctorContext, monkeypatch: pytest.MonkeyPatch) -> None:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        free = int(sock.getsockname()[1])
    monkeypatch.setattr(doctor, "CORE_PORT", free)
    assert (await check_port(ctx)).status == "ok"


async def test_port_taken_by_santro_or_someone_else(ctx: DoctorContext, busy_port: int) -> None:
    with respx.mock() as router:
        health = router.get(f"http://127.0.0.1:{busy_port}/api/v1/health")
        health.mock(
            return_value=httpx.Response(
                200, json={"status": "ok", "version": "0.1.0", "contract_version": "1.2.0"}
            )
        )
        santro = await check_port(ctx)
        assert santro.status == "ok" and "Santro itself" in santro.detail, santro
        health.mock(return_value=httpx.Response(404, text="nginx"))
        other = await check_port(ctx)
    assert other.status == "fail" and "another program" in other.detail


async def test_microphone(ctx: DoctorContext, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(doctor.importlib.util, "find_spec", lambda _name: object())
    devices = {"input": [{"id": "USB Mic, WASAPI", "name": "USB Mic", "default": True}]}
    monkeypatch.setattr(doctor, "_list_devices", lambda: devices)
    ok = await check_microphone(ctx)
    assert ok.status == "ok" and "USB Mic" in ok.detail

    assert ctx.settings is not None
    ctx.settings = ctx.settings.model_copy(
        update={"voice": ctx.settings.voice.model_copy(update={"input_device": "Headset"})}
    )
    gone = await check_microphone(ctx)
    assert gone.status == "fail" and "'Headset'" in gone.detail

    monkeypatch.setattr(doctor, "_list_devices", lambda: {"input": [], "output": []})
    assert (await check_microphone(ctx)).status == "fail"

    def no_portaudio() -> dict[str, list[dict[str, object]]]:
        raise RuntimeError("OSError: PortAudio library not found")

    monkeypatch.setattr(doctor, "_list_devices", no_portaudio)
    missing = await check_microphone(ctx)
    assert missing.status == "fail" and "libportaudio2" in (missing.fix or "")


async def test_microphone_without_the_voice_extra(
    ctx: DoctorContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(doctor.importlib.util, "find_spec", lambda _name: None)
    skipped = await check_microphone(ctx)
    assert skipped.status == "warn" and "--extra voice" in (skipped.fix or "")


async def test_run_checks_isolates_crashes_and_renders(tmp_path: Path) -> None:
    async def explodes(_ctx: DoctorContext) -> Check:
        raise ValueError("bug")

    async def passes(_ctx: DoctorContext) -> Check:
        return Check("fine", "ok", "all good")

    results = await run_checks(get_paths(tmp_path).ensure(), CoreEnv(), (passes, explodes))
    assert [(c.name, c.status) for c in results] == [("fine", "ok"), ("explodes", "fail")]
    text = render([*results, Check("x", "warn", "meh", "do this")])
    assert "✗ explodes" in text and "→ do this" in text and "1 problem(s) to fix" in text
    assert render([Check("a", "ok", "fine")]).endswith("All good.")


def test_cli_exit_code(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from santro.__main__ import main

    async def fake_checks(*_args: object) -> list[Check]:
        return [Check("ollama", "fail", "not reachable", "ollama serve")]

    monkeypatch.setattr(doctor, "run_checks", fake_checks)
    assert main(["doctor"]) == 1
    assert "✗ ollama" in capsys.readouterr().out
    assert main(["doctor", "--json"]) == 1
    assert '"status": "fail"' in capsys.readouterr().out
