"""End-to-end smoke test: start the real core as a process and drive it like the app does.

    uv run python scripts/e2e_smoke.py           # your models: Ollama must be running
    uv run python scripts/e2e_smoke.py --fake    # scripted model, offline (CI)
    uv run python scripts/e2e_smoke.py --fake --serve   # just run a smoke core for the app

Every run uses a throwaway ``SANTRO_HOME`` and a free port, so it never touches your real data
or a core you already have running. Scenarios, each checked over REST and the WebSocket:

1. **conversation:** a fast-path question, then a streamed model reply.
2. **approval:** the model writes a file through ``fs.write``; the core asks for approval, the
   smoke test approves it, and the file appears with the right content.
3. **kill:** the model asks to run a long shell command; while that approval is pending,
   ``POST /kill`` cancels the run, expires the approval and leaves nothing running.
4. **brief:** ``POST /briefs/morning/run`` produces a ``brief`` notification.

Every run's events must start with ``run.started`` and end with ``run.finished``. With real
models, step 2 and 3 depend on the model choosing the tool; a refusal is reported as a failure
with the model's reply, so you can see what it did instead.

Exit codes: 0 all passed, 1 a scenario failed, 2 the core didn't start.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import websockets

from santro.observability.console import utf8_stdio

REPO = Path(__file__).resolve().parent.parent
SMOKE_TEXT = "hello from santro"
SLOW_COMMAND = ["python", "-c", "import time; time.sleep(120)"]
START_TIMEOUT_S = 90.0


# ----------------------------------------------------------------------------- setup


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


@dataclass(frozen=True, slots=True)
class Prompts:
    """What the smoke test says in each scenario (scripted answers in ``--fake``)."""

    chat: str
    write: str
    slow: str


def prompts(sandbox: Path) -> Prompts:
    target = (sandbox / "smoke.txt").as_posix()
    return Prompts(
        chat="In one short sentence, what can you help me with?",
        write=f"Create the file {target} containing exactly this text: {SMOKE_TEXT}",
        slow=(
            "Run this exact command with the shell tool and wait for it: "
            + " ".join(SLOW_COMMAND[:2])
            + f' "{SLOW_COMMAND[2]}"'
        ),
    )


def fake_script(sandbox: Path, said: Prompts) -> dict[str, Any]:
    target = (sandbox / "smoke.txt").as_posix()
    return {
        "rules": [
            {"when": said.chat, "text": "I can open apps, manage files, read email and more."},
            {
                "when": said.write,
                "tool_calls": [["fs.write", {"path": target, "content": SMOKE_TEXT}]],
                "text": "Saved smoke.txt.",
            },
            # For the app's own e2e tests (--serve): something slow enough to cancel.
            {"when": "slow please", "text": "Finally done.", "delay_s": 60},
            {
                "when": said.slow,
                "tool_calls": [["shell.run", {"argv": SLOW_COMMAND, "timeout_s": 600}]],
                "text": "Done.",
            },
            # The app's e2e tests against the real core (E2E_TARGET=real); after the smoke
            # scenarios' own rules, so those always win.
            {
                "when": "please approve",
                "tool_calls": [
                    [
                        "fs.write",
                        {
                            "path": (sandbox / "approved.txt").as_posix(),
                            "content": "approved from the app",
                        },
                    ]
                ],
                "text": "Saved approved.txt.",
            },
            {
                "when": "approve running this shell command",
                "tool_calls": [["shell.run", {"argv": ["git", "--version"]}]],
                "text": "Ran git --version.",
            },
            {"when": "hello from chat", "text": "Here's what I found about hello from chat."},
            {"when": "slow", "text": "Finally done.", "delay_s": 60},
        ]
    }


def write_home(home: Path, sandbox: Path) -> None:
    sandbox.mkdir(parents=True, exist_ok=True)
    (home / "santro.toml").write_text(
        "\n".join(
            [
                "[user]",
                'name = "Smoke"',
                'timezone = "UTC"',
                "[quiet_hours]",
                "enabled = false",
                "[fs]",
                f"allowed_roots = [{json.dumps(sandbox.as_posix())}]",
                "",
            ]
        ),
        encoding="utf-8",
    )
    user_home = Path(os.environ.get("SANTRO_HOME", "~/.santro")).expanduser()
    benchmark = user_home / "benchmark.json"
    if benchmark.is_file():  # same profile as the real core on this PC
        shutil.copy(benchmark, home / "benchmark.json")


@dataclass
class Core:
    process: subprocess.Popen[bytes]
    base_url: str
    token: str
    home: Path
    log: Path


@contextlib.asynccontextmanager
async def running_core(
    *, fake: bool, keep_home: bool, port: int | None = None
) -> AsyncIterator[tuple[Core, Prompts]]:
    home = Path(tempfile.mkdtemp(prefix="santro-smoke-"))
    sandbox = home / "sandbox"
    write_home(home, sandbox)
    said = prompts(sandbox)
    port = port or free_port()
    env = {
        **os.environ,
        "SANTRO_HOME": str(home),
        "SANTRO_VOICE_AUTOSTART": "0",
        "SANTRO_PROACTIVE": "0",
        "SANTRO_TOOL_SERVERS": "fs,shell",
        "SANTRO_LOG_CONSOLE": "0",
        "PYTHONUNBUFFERED": "1",
    }
    if fake:
        script = home / "fake_script.json"
        script.write_text(json.dumps(fake_script(sandbox, said), indent=2), encoding="utf-8")
        env.update(SANTRO_LLM_PROVIDER="fake", SANTRO_FAKE_SCRIPT=str(script))
    log = home / "core.out"
    process = spawn_core(port, env, log)
    core = Core(process, f"http://127.0.0.1:{port}/api/v1", "", home, log)
    try:
        core.token = await wait_ready(core)
        yield core, said
    finally:
        exit_code = stop(process)
        if exit_code not in (0, None) and sys.platform != "win32":
            print(f"warning: core exited with {exit_code}; log: {log}")
        if keep_home:
            print(f"kept {home}")
        else:
            shutil.rmtree(home, ignore_errors=True)


def spawn_core(port: int, env: dict[str, str], log: Path) -> subprocess.Popen[bytes]:
    """``python -m santro serve`` in its own process group (so Ctrl+Break reaches it alone)."""
    flags = 0
    if sys.platform == "win32":
        flags = subprocess.CREATE_NEW_PROCESS_GROUP
    with log.open("wb") as out:
        return subprocess.Popen(  # noqa: S603 - our own interpreter and package
            [sys.executable, "-m", "santro", "serve", "--port", str(port)],
            env=env,
            stdout=out,
            stderr=subprocess.STDOUT,
            cwd=REPO,
            creationflags=flags,
        )


async def wait_ready(core: Core) -> str:
    deadline = time.monotonic() + START_TIMEOUT_S
    async with httpx.AsyncClient(timeout=2, trust_env=False) as http:
        while time.monotonic() < deadline:
            if core.process.poll() is not None:
                raise StartError(f"core exited ({core.process.returncode}); see {core.log}")
            try:
                response = await http.get(f"{core.base_url}/health")
                token_file = core.home / "auth_token"
                if response.status_code == 200 and token_file.is_file():
                    token = token_file.read_text(encoding="utf-8").strip()
                    if await tools_ready(http, core.base_url, token):
                        return token
            except httpx.HTTPError:
                pass
            await asyncio.sleep(0.2)
    raise StartError(f"core didn't answer /health within {START_TIMEOUT_S:g} s; see {core.log}")


NEEDED_TOOLS = {"fs.write", "shell.run"}


async def tool_names(http: httpx.AsyncClient, base_url: str, token: str) -> set[str]:
    response = await http.get(f"{base_url}/tools", headers={"Authorization": f"Bearer {token}"})
    response.raise_for_status()
    return {str(t["name"]) for t in response.json()}


async def tools_ready(http: httpx.AsyncClient, base_url: str, token: str) -> bool:
    """The tool servers start in the background; the scenarios need fs and shell."""
    return await tool_names(http, base_url, token) >= NEEDED_TOOLS


def stop(process: subprocess.Popen[bytes]) -> int | None:
    """Ask the core to shut down cleanly (Ctrl+C), then insist."""
    if process.poll() is not None:
        return process.returncode
    if sys.platform == "win32":
        process.send_signal(signal.CTRL_BREAK_EVENT)
    else:
        process.send_signal(signal.SIGINT)
    try:
        return process.wait(timeout=30)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()
        return None


class StartError(Exception):
    pass


class SmokeError(Exception):
    pass


# ----------------------------------------------------------------------------- client


@dataclass
class Events:
    """Every WebSocket event, in order (the app's view of the core)."""

    items: list[dict[str, Any]] = field(default_factory=list)
    changed: asyncio.Event = field(default_factory=asyncio.Event)

    def add(self, event: dict[str, Any]) -> None:
        self.items.append(event)
        self.changed.set()

    def for_run(self, run_id: str) -> list[dict[str, Any]]:
        def belongs(e: dict[str, Any]) -> bool:
            data = e.get("data", {})
            approval = data.get("approval") or {}
            return run_id in (data.get("run_id"), approval.get("run_id"))

        return [e for e in self.items if belongs(e)]

    async def wait(
        self, predicate: Callable[[dict[str, Any]], bool], wait_s: float, what: str
    ) -> dict[str, Any]:
        deadline = time.monotonic() + wait_s
        seen = 0
        while True:
            for event in self.items[seen:]:
                if predicate(event):
                    return event
            seen = len(self.items)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise SmokeError(f"timed out after {wait_s:g} s waiting for {what}")
            self.changed.clear()
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self.changed.wait(), remaining)

    async def finished(self, run_id: str, wait_s: float) -> dict[str, Any]:
        return await self.wait(
            lambda e: e["type"] == "run.finished" and e["data"]["run_id"] == run_id,
            wait_s,
            f"run.finished for {run_id}",
        )


@dataclass
class Smoke:
    http: httpx.AsyncClient
    events: Events
    said: Prompts
    sandbox: Path
    fake: bool
    timeout_s: float

    async def call(self, method: str, path: str, **kwargs: Any) -> Any:
        response = await self.http.request(method, path, **kwargs)
        if response.status_code >= 400:
            raise SmokeError(f"{method} {path} → {response.status_code}: {response.text[:300]}")
        if response.headers.get("x-santro-contract") is None:
            raise SmokeError(f"{method} {path}: no X-Santro-Contract header")
        return response.json() if response.content else None

    async def send(self, session_id: str, text: str) -> str:
        accepted = await self.call(
            "POST", f"/sessions/{session_id}/messages", json={"content": text}
        )
        return str(accepted["run_id"])

    def reply(self, run_id: str) -> str:
        done = [e for e in self.events.for_run(run_id) if e["type"] == "assistant.done"]
        return str(done[-1]["data"]["message"]["content"]) if done else ""

    def check_order(self, run_id: str) -> None:
        types = [e["type"] for e in self.events.for_run(run_id) if e["type"] != "approval.resolved"]
        if not types or types[0] != "run.started" or types[-1] != "run.finished":
            raise SmokeError(f"run {run_id}: events out of order: {types}")
        if types.count("run.finished") != 1:
            raise SmokeError(f"run {run_id}: run.finished {types.count('run.finished')} times")

    # ------------------------------------------------------------------ scenarios

    async def conversation(self) -> str:
        session = await self.call("POST", "/sessions", json={"title": "Smoke"})
        fast = await self.send(session["id"], "what time is it?")
        finished = await self.events.finished(fast, 30)
        self.check_order(fast)
        started = next(e for e in self.events.for_run(fast) if e["type"] == "run.started")
        if started["data"]["route"] != "fast" or "it's" not in self.reply(fast).lower():
            raise SmokeError(f"fast path: route {started['data']['route']}, {self.reply(fast)!r}")
        chat = await self.send(session["id"], self.said.chat)
        finished = await self.events.finished(chat, self.timeout_s)
        self.check_order(chat)
        tokens = [e for e in self.events.for_run(chat) if e["type"] == "assistant.token"]
        if finished["data"]["status"] != "succeeded" or not tokens or not self.reply(chat).strip():
            raise SmokeError(
                f"chat: {finished['data']['status']}, {len(tokens)} tokens, {self.reply(chat)!r}"
            )
        messages = await self.call("GET", f"/sessions/{session['id']}/messages")
        if len(messages["items"]) < 4:
            raise SmokeError(f"chat: {len(messages['items'])} messages stored, expected 4")
        return f"fast path + {len(tokens)} streamed tokens"

    async def approval(self) -> str:
        session = await self.call("POST", "/sessions", json={"title": "Smoke approval"})
        run_id = await self.send(session["id"], self.said.write)
        requested = await self.wait_approval(run_id)
        approval = requested["data"]["approval"]
        if (approval["tool"], approval["tier"]) != ("fs.write", "write"):
            raise SmokeError(f"approval for {approval['tool']} ({approval['tier']})")
        await self.call("POST", f"/approvals/{approval['id']}", json={"decision": "approve"})
        finished = await self.events.finished(run_id, self.timeout_s)
        self.check_order(run_id)
        target = self.sandbox / "smoke.txt"
        content = target.read_text(encoding="utf-8").strip() if target.exists() else None
        if finished["data"]["status"] != "succeeded" or content != SMOKE_TEXT:
            raise SmokeError(f"approval: run {finished['data']['status']}, file {content!r}")
        actions = await self.call("GET", "/actions", params={"run_id": run_id})
        statuses = {a["tool"]: a["status"] for a in actions["items"]}
        if statuses.get("fs.write") != "succeeded":
            raise SmokeError(f"approval: actions {statuses}")
        return "fs.write approved, file written"

    async def kill(self) -> str:
        session = await self.call("POST", "/sessions", json={"title": "Smoke kill"})
        run_id = await self.send(session["id"], self.said.slow)
        requested = await self.wait_approval(run_id)
        if requested["data"]["approval"]["tier"] != "dangerous":
            raise SmokeError(f"kill: approval tier {requested['data']['approval']['tier']}")
        started = time.monotonic()
        result = await self.call("POST", "/kill")
        elapsed_ms = (time.monotonic() - started) * 1000
        finished = await self.events.finished(run_id, 10)
        self.check_order(run_id)
        pending = await self.call("GET", "/approvals", params={"status": "pending"})
        running = await self.call("GET", "/actions", params={"status": "running"})
        if finished["data"]["status"] != "cancelled" or pending["items"] or running["items"]:
            raise SmokeError(
                f"kill: run {finished['data']['status']}, {len(pending['items'])} pending "
                f"approvals, {len(running['items'])} running actions"
            )
        if result["cancelled_runs"] < 1:
            raise SmokeError(f"kill: {result}")
        return f"/kill in {elapsed_ms:.0f} ms, run cancelled, approval expired"

    async def brief(self) -> str:
        accepted = await self.call("POST", "/briefs/morning/run")
        run_id = str(accepted["run_id"])
        finished = await self.events.finished(run_id, self.timeout_s)
        self.check_order(run_id)
        note = await self.events.wait(
            lambda e: e["type"] == "notification" and e["data"]["notification"]["kind"] == "brief",
            10,
            "the brief notification",
        )
        if finished["data"]["status"] != "succeeded":
            raise SmokeError(f"brief: run {finished['data']['status']}")
        return f"brief “{note['data']['notification']['title']}”"

    async def wait_approval(self, run_id: str) -> dict[str, Any]:
        """The run's approval request; fails (with the reply) if the run ends without one."""
        event = await self.events.wait(
            lambda e: (
                (e["type"] == "approval.requested" and e["data"]["approval"]["run_id"] == run_id)
                or (e["type"] == "run.finished" and e["data"]["run_id"] == run_id)
            ),
            self.timeout_s,
            "an approval request",
        )
        if event["type"] == "run.finished":
            raise SmokeError(
                f"the run ended ({event['data']['status']}) without asking for approval; "
                f"reply: {self.reply(run_id)[:200]!r}"
            )
        return event


async def scenario(name: str, fn: Callable[[], Awaitable[str]]) -> tuple[str, bool, str]:
    started = time.monotonic()
    try:
        detail = await fn()
    except SmokeError as exc:
        return name, False, str(exc)
    return name, True, f"{detail} ({time.monotonic() - started:.1f} s)"


async def run(fake: bool, *, keep_home: bool, timeout_s: float) -> int:
    try:
        async with running_core(fake=fake, keep_home=keep_home) as (core, said):
            headers = {"Authorization": f"Bearer {core.token}"}
            async with (
                httpx.AsyncClient(
                    base_url=core.base_url, headers=headers, timeout=30, trust_env=False
                ) as http,
                websockets.connect(
                    core.base_url.replace("http://", "ws://") + f"/events?token={core.token}"
                ) as ws,
            ):
                events = Events()
                hello = json.loads(await ws.recv())
                if hello.get("type") != "hello":
                    print(f"error: first WebSocket event was {hello.get('type')}")
                    return 1

                async def pump() -> None:
                    async for raw in ws:
                        events.add(json.loads(raw))

                reader = asyncio.create_task(pump())
                smoke = Smoke(http, events, said, core.home / "sandbox", fake, timeout_s)
                health = await smoke.call("GET", "/health")
                print(
                    f"core {health['version']} · contract {health['contract_version']} · "
                    f"profile {health['profile']} · {'scripted model' if fake else 'real models'}"
                )
                results = []
                for name, fn in (
                    ("conversation", smoke.conversation),
                    ("approval", smoke.approval),
                    ("kill", smoke.kill),
                    ("brief", smoke.brief),
                ):
                    outcome = await scenario(name, fn)
                    results.append(outcome)
                    print(f"{'✓' if outcome[1] else '✗'} {outcome[0]:<13}{outcome[2]}", flush=True)
                reader.cancel()
                with contextlib.suppress(asyncio.CancelledError, websockets.ConnectionClosed):
                    await reader
    except StartError as exc:
        print(f"error: {exc}")
        return 2
    failed = [r for r in results if not r[1]]
    print("smoke passed" if not failed else f"smoke failed: {', '.join(r[0] for r in failed)}")
    return 1 if failed else 0


async def serve(*, keep_home: bool, port: int | None) -> int:
    """Run a scripted smoke core until Ctrl+C (for the app's end-to-end tests)."""
    async with running_core(fake=True, keep_home=keep_home, port=port) as (core, said):
        print(
            json.dumps(
                {
                    "base_url": core.base_url,
                    "token": core.token,
                    "scripted": {"chat": said.chat, "write": said.write, "slow": said.slow},
                }
            ),
            flush=True,
        )
        with contextlib.suppress(asyncio.CancelledError):
            # A short poll, not a thread blocked in wait(): Ctrl+C must cancel this promptly
            # so the core is stopped cleanly (signal handlers aren't portable to Windows).
            while core.process.poll() is None:  # noqa: ASYNC110
                await asyncio.sleep(0.5)
    return 0


def main(argv: list[str] | None = None) -> int:
    utf8_stdio()
    parser = argparse.ArgumentParser(prog="e2e_smoke", description=__doc__.split("\n\n")[0])
    parser.add_argument("--fake", action="store_true", help="scripted model (no Ollama)")
    parser.add_argument("--serve", action="store_true", help="only start a scripted smoke core")
    parser.add_argument("--timeout", type=float, default=180.0, help="seconds per model turn")
    parser.add_argument("--keep-home", action="store_true", help="keep the temporary SANTRO_HOME")
    parser.add_argument("--port", type=int, help="with --serve: listen on this port")
    args = parser.parse_args(argv)
    try:
        if args.serve:
            return asyncio.run(serve(keep_home=args.keep_home, port=args.port))
        return asyncio.run(run(args.fake, keep_home=args.keep_home, timeout_s=args.timeout))
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
