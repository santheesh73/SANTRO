"""``github`` tool server: repositories, issues, pull requests and CI, with a personal access
token from the keyring (``santro auth github``).

Issue and pull request titles, and CI logs, are written by other people, so those tools are
``untrusted_output``. Commenting and creating issues are ``write`` (they post as the user).
"""

from __future__ import annotations

from typing import Literal

from pydantic import Field

from santro.tools.integrations.github import (
    Created,
    GitHub,
    Issue,
    PullRequest,
    Repo,
    RunLogs,
    WorkflowRun,
)
from santro.tools.sdk import Tier, ToolContext, ToolServer

server = ToolServer("github")

State = Literal["open", "closed", "all"]


def _client(ctx: ToolContext) -> GitHub:
    return GitHub.from_keyring(ctx.http)


@server.tool(
    tier=Tier.READ,
    description="List the user's GitHub repositories (most recently updated first), "
    "optionally filtered by name.",
)
async def repos(
    ctx: ToolContext, query: str | None = None, limit: int = Field(20, ge=1, le=100)
) -> list[Repo]:
    return await _client(ctx).repos(query, limit)


@server.tool(
    tier=Tier.READ,
    description="List issues in a repository (owner/name), open by default.",
    untrusted_output=True,
)
async def issues(
    ctx: ToolContext,
    repo: str,
    state: State = "open",
    labels: list[str] | None = None,
    limit: int = Field(20, ge=1, le=50),
) -> list[Issue]:
    return await _client(ctx).issues(repo, state=state, labels=labels, limit=limit)


@server.tool(
    tier=Tier.READ,
    description="List pull requests in a repository (owner/name), open by default.",
    untrusted_output=True,
)
async def pulls(
    ctx: ToolContext, repo: str, state: State = "open", limit: int = Field(20, ge=1, le=50)
) -> list[PullRequest]:
    return await _client(ctx).pulls(repo, state=state, limit=limit)


@server.tool(
    tier=Tier.READ,
    description="Show the latest GitHub Actions runs (status and result) for a repository, "
    "optionally for one branch.",
)
async def ci_status(
    ctx: ToolContext, repo: str, branch: str | None = None, limit: int = Field(5, ge=1, le=30)
) -> list[WorkflowRun]:
    return await _client(ctx).runs(repo, branch=branch, limit=limit)


@server.tool(
    tier=Tier.READ,
    description="Get the end of the logs of the failed jobs in a CI run (default: the latest "
    "failed run) to explain why it failed.",
    untrusted_output=True,
    timeout_s=60,
)
async def ci_logs(
    ctx: ToolContext,
    repo: str,
    run_id: int | None = None,
    tail_lines: int = Field(80, ge=10, le=400),
) -> RunLogs:
    return await _client(ctx).failed_logs(repo, run_id=run_id, tail_lines=tail_lines)


@server.tool(
    tier=Tier.WRITE,
    description="Post a comment on an issue or pull request, as the user.",
)
async def comment(
    ctx: ToolContext,
    repo: str,
    number: int = Field(ge=1),
    body: str = Field(min_length=1, max_length=65_000),
) -> Created:
    return await _client(ctx).comment(repo, number, body)


@server.tool(tier=Tier.WRITE, description="Open a new issue in a repository, as the user.")
async def create_issue(
    ctx: ToolContext,
    repo: str,
    title: str = Field(min_length=1, max_length=256),
    body: str = Field("", max_length=65_000),
    labels: list[str] | None = None,
) -> Created:
    return await _client(ctx).create_issue(repo, title, body, labels)


if __name__ == "__main__":
    server.run()
