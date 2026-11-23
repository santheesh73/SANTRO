"""Sandbox helpers for the ``fs`` and ``shell`` servers: path containment and process control.

* Every path is ``expanduser``-ed and fully resolved (symlinks followed, ``..`` collapsed)
  before the containment check, so neither traversal nor a symlink can escape the allowed roots.
* Commands run without a shell, from an allow-list of bare program names, in their own process
  group, and the whole group is killed on timeout or cancellation.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import shutil
import signal
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from santro.api.schemas import Settings
from santro.tools.sdk import ToolError


def allowed_roots(settings: Settings) -> list[Path]:
    """Configured roots that exist, resolved. Missing folders are skipped, not created."""
    roots: list[Path] = []
    for raw in settings.fs.allowed_roots:
        path = Path(raw).expanduser()
        with contextlib.suppress(OSError):
            resolved = path.resolve(strict=True)
            if resolved.is_dir() and resolved not in roots:
                roots.append(resolved)
    return roots


def resolve_inside(raw: str, roots: list[Path], *, must_exist: bool = False) -> Path:
    """Resolve ``raw`` (absolute, ``~``, or relative to the first root) inside one of ``roots``.

    Raises ``ToolError("permission")`` for anything outside, ``not_found`` if required.
    """
    if not roots:
        raise ToolError(
            "permission",
            "No folders are allowed. Add some under [fs] allowed_roots in santro.toml.",
        )
    if "\x00" in raw:
        raise ToolError("invalid_args", "Path contains a NUL byte")
    candidate = Path(raw).expanduser()
    if not candidate.is_absolute():
        candidate = roots[0] / candidate
    try:
        resolved = candidate.resolve(strict=False)
    except (OSError, RuntimeError) as exc:  # RuntimeError: symlink loop
        raise ToolError("invalid_args", f"Can't resolve {raw}") from exc
    if not any(resolved == root or resolved.is_relative_to(root) for root in roots):
        raise ToolError("permission", f"{raw} is outside the folders Santro may use")
    if must_exist and not resolved.exists():
        raise ToolError("not_found", f"{raw} does not exist")
    return resolved


# ----------------------------------------------------------------------------- processes


def program_allowed(program: str, allowlist: list[str]) -> bool:
    """Bare names only (no paths); ``.exe``/``.cmd``/``.bat`` and case ignored on Windows."""
    if not program or any(sep in program for sep in ("/", "\\")) or program in (".", ".."):
        return False
    name = program
    if sys.platform == "win32":
        name = name.lower()
        for suffix in (".exe", ".cmd", ".bat", ".com"):
            name = name.removesuffix(suffix)
        allowed = {a.lower() for a in allowlist}
    else:
        allowed = set(allowlist)
    return name in allowed


@dataclass(frozen=True, slots=True)
class ProcessResult:
    exit_code: int | None
    stdout: str
    stderr: str
    truncated: bool
    timed_out: bool


def _truncate(data: bytes, limit: int) -> tuple[str, bool]:
    text = data.decode("utf-8", errors="replace")
    if len(text) <= limit:
        return text, False
    head = limit // 4
    tail = limit - head
    return text[:head] + f"\n…[{len(text) - limit} chars omitted]…\n" + text[-tail:], True


class _Capture:
    """Collects a stream, keeping at most ``cap`` bytes of head and of tail.

    The buffers live on the object, so whatever was read before a timeout survives even if
    the reader has to be abandoned (e.g. a grandchild still holds the pipe open).
    """

    def __init__(self, cap: int) -> None:
        self.cap = cap
        self.head = bytearray()
        self.tail = bytearray()
        self.total = 0

    async def consume(self, stream: asyncio.StreamReader | None) -> None:
        if stream is None:
            return
        while chunk := await stream.read(65536):
            self.total += len(chunk)
            if len(self.head) < self.cap:
                take = self.cap - len(self.head)
                self.head += chunk[:take]
                chunk = chunk[take:]
            if chunk:
                self.tail += chunk
                del self.tail[: max(0, len(self.tail) - self.cap)]

    def value(self) -> bytes:
        if self.total > len(self.head) + len(self.tail):
            return bytes(self.head) + b"\n...\n" + bytes(self.tail)
        return bytes(self.head + self.tail)


async def run_program(
    argv: list[str], *, cwd: Path, timeout_s: float, output_limit: int
) -> ProcessResult:
    executable = shutil.which(argv[0])
    if executable is None:
        raise ToolError("not_found", f"{argv[0]} is not installed or not on PATH")
    kwargs: dict[str, object] = {}
    if sys.platform == "win32":
        kwargs["creationflags"] = 0x00000200  # CREATE_NEW_PROCESS_GROUP
    else:
        kwargs["start_new_session"] = True
    process = await asyncio.create_subprocess_exec(
        executable,
        *argv[1:],
        cwd=str(cwd),
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        **kwargs,  # type: ignore[arg-type]
    )
    out = _Capture(output_limit * 4)
    err = _Capture(output_limit * 4)

    async def finish() -> None:
        await asyncio.gather(out.consume(process.stdout), err.consume(process.stderr))
        await process.wait()

    job = asyncio.ensure_future(finish())
    timed_out = False
    try:
        # shield: a timeout must not cancel the readers before the tree is killed.
        await asyncio.wait_for(asyncio.shield(job), timeout_s)
    except TimeoutError:
        timed_out = True
        await kill_tree_and_wait(process)
        # Pick up what was still in the pipes; give up after 2 s (a pipe held open elsewhere).
        with contextlib.suppress(Exception):
            await asyncio.wait_for(asyncio.shield(job), 2)
        job.cancel()
    except asyncio.CancelledError:
        kill_tree(process)
        job.cancel()
        raise
    stdout, cut_out = _truncate(out.value(), output_limit)
    stderr, cut_err = _truncate(err.value(), output_limit)
    return ProcessResult(
        exit_code=process.returncode,
        stdout=stdout,
        stderr=stderr,
        truncated=cut_out or cut_err,
        timed_out=timed_out,
    )


async def kill_tree_and_wait(process: asyncio.subprocess.Process) -> None:
    """Kill the whole tree; on Windows wait (≤ 5 s) for ``taskkill /T`` to finish first."""
    if process.returncode is not None:
        return
    if sys.platform == "win32":
        with contextlib.suppress(OSError, TimeoutError):
            killer = await asyncio.create_subprocess_exec(
                "taskkill",
                "/F",
                "/T",
                "/PID",
                str(process.pid),
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            await asyncio.wait_for(killer.wait(), 5)
    kill_tree(process)


def kill_tree(process: asyncio.subprocess.Process) -> None:
    """Kill the process and everything it started (its own group/session)."""
    if process.returncode is not None:
        return
    with contextlib.suppress(ProcessLookupError, OSError):
        if sys.platform == "win32":
            # taskkill /T ends the whole tree; fire-and-forget here (sync path), no shell.
            subprocess.Popen(  # noqa: S603
                ["taskkill", "/F", "/T", "/PID", str(process.pid)],  # noqa: S607
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            process.kill()
        else:
            os.killpg(process.pid, signal.SIGKILL)
