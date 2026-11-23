"""``shell`` tool server: run one allow-listed program, without a shell (``dangerous``).

* ``argv[0]`` must be a bare program name in ``settings.shell.allowlist``. No paths, and no shell,
  so ``;``, ``&&``, pipes and ``$()`` are just literal arguments.
* ``cwd`` must be inside ``settings.fs.allowed_roots``.
* Timeout (default 60 s, max 600 s) kills the whole process tree; stdout and stderr are each
  truncated to 8 KB (head and tail kept).
"""

from __future__ import annotations

import time

from pydantic import BaseModel, Field

from santro.tools.sandbox import allowed_roots, program_allowed, resolve_inside, run_program
from santro.tools.sdk import Tier, ToolContext, ToolError, ToolServer

server = ToolServer("shell")

OUTPUT_LIMIT = 8 * 1024
MAX_TIMEOUT_S = 600


class CommandResult(BaseModel):
    argv: list[str]
    cwd: str
    exit_code: int | None
    stdout: str
    stderr: str
    truncated: bool
    timed_out: bool
    duration_ms: int


@server.tool(
    tier=Tier.DANGEROUS,
    description=(
        "Run one allow-listed program with arguments (argv list, no shell) in an allowed folder "
        "and return its exit code and output."
    ),
    untrusted_output=True,
    timeout_s=MAX_TIMEOUT_S + 15,
)
async def run(
    ctx: ToolContext,
    argv: list[str] = Field(min_length=1, max_length=64),
    cwd: str | None = None,
    timeout_s: int = Field(60, ge=1, le=MAX_TIMEOUT_S),
) -> CommandResult:
    settings = ctx.settings
    program = argv[0]
    if not program_allowed(program, settings.shell.allowlist):
        allowed = ", ".join(settings.shell.allowlist) or "nothing"
        raise ToolError(
            "permission",
            f"{program!r} is not in the shell allow-list ({allowed}). "
            "Add it under [shell] allowlist in santro.toml.",
        )
    if any("\x00" in arg for arg in argv):
        raise ToolError("invalid_args", "Arguments contain a NUL byte")
    roots = allowed_roots(settings)
    folder = resolve_inside(cwd, roots, must_exist=True) if cwd else (roots[0] if roots else None)
    if folder is None:
        raise ToolError("permission", "No allowed folder to run in (see [fs] allowed_roots)")
    if not folder.is_dir():
        raise ToolError("invalid_args", f"{cwd} is not a folder")
    started = time.monotonic()
    result = await run_program(
        list(argv), cwd=folder, timeout_s=timeout_s, output_limit=OUTPUT_LIMIT
    )
    ctx.log.info(
        "shell.ran", program=program, exit_code=result.exit_code, timed_out=result.timed_out
    )
    return CommandResult(
        argv=list(argv),
        cwd=str(folder),
        exit_code=result.exit_code,
        stdout=result.stdout,
        stderr=result.stderr,
        truncated=result.truncated,
        timed_out=result.timed_out,
        duration_ms=round((time.monotonic() - started) * 1000),
    )


if __name__ == "__main__":
    server.run()
