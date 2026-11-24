"""GitHub REST API client (personal access token from the keyring).

``SANTRO_GITHUB_API_URL`` points it at GitHub Enterprise (default ``https://api.github.com``).
"""

from __future__ import annotations

import os
import re
from collections import deque
from typing import Any

import httpx
from pydantic import BaseModel

from santro.config.secrets import GITHUB_TOKEN, KeyringSecrets, SecretSource
from santro.tools.sdk import ToolError

DEFAULT_API_URL = "https://api.github.com"
API_VERSION = "2022-11-28"
REPO_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})/[A-Za-z0-9._-]{1,100}$")
FAILED_CONCLUSIONS = frozenset({"failure", "timed_out", "startup_failure"})
MAX_LOG_JOBS = 3
_ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
_TIMESTAMP = re.compile(r"^﻿?\d{4}-\d\d-\d\dT[\d:.]+Z ")

NOT_CONNECTED = "GitHub isn't connected. Run `santro auth github` to add a personal access token."


# ----------------------------------------------------------------------------- models


class Repo(BaseModel):
    full_name: str
    private: bool
    default_branch: str
    open_issues: int
    updated_at: str
    url: str


class Issue(BaseModel):
    number: int
    title: str
    state: str
    author: str
    labels: list[str]
    comments: int
    updated_at: str
    url: str


class PullRequest(BaseModel):
    number: int
    title: str
    state: str
    author: str
    draft: bool
    head: str
    base: str
    updated_at: str
    url: str


class WorkflowRun(BaseModel):
    id: int
    workflow: str
    status: str
    conclusion: str | None
    branch: str | None
    sha: str
    event: str
    created_at: str
    url: str


class JobLog(BaseModel):
    job_id: int
    job: str
    conclusion: str | None
    failed_step: str | None
    log_tail: str
    url: str


class RunLogs(BaseModel):
    run: WorkflowRun
    jobs: list[JobLog]


class Created(BaseModel):
    number: int | None = None
    id: int
    url: str


class Account(BaseModel):
    login: str
    scopes: list[str]


# ----------------------------------------------------------------------------- client


def check_repo(repo: str) -> str:
    repo = repo.strip().removeprefix("https://github.com/").removesuffix(".git").strip("/")
    if not REPO_RE.match(repo):
        raise ToolError("invalid_args", f"{repo!r} isn't a repository; use owner/name")
    return repo


class GitHub:
    """Thin async wrapper over the endpoints Santro uses."""

    def __init__(self, http: httpx.AsyncClient, token: str, *, base_url: str | None = None) -> None:
        self._http = http
        self._token = token
        self._base = (
            base_url or os.environ.get("SANTRO_GITHUB_API_URL") or DEFAULT_API_URL
        ).rstrip("/")

    @classmethod
    def from_keyring(cls, http: httpx.AsyncClient, secrets: SecretSource | None = None) -> GitHub:
        token = (secrets or KeyringSecrets()).get(GITHUB_TOKEN)
        if not token:
            raise ToolError("permission", NOT_CONNECTED)
        return cls(http, token)

    # -- plumbing ----------------------------------------------------------------------

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self._token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": API_VERSION,
            "User-Agent": "santro",
        }

    async def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json: dict[str, Any] | None = None,
        follow_redirects: bool = True,
    ) -> httpx.Response:
        try:
            response = await self._http.request(
                method,
                self._base + path,
                params=params,
                json=json,
                headers=self._headers(),
                follow_redirects=follow_redirects,
            )
        except httpx.TimeoutException as exc:
            raise ToolError("timeout", "GitHub didn't answer in time") from exc
        except httpx.HTTPError as exc:
            raise ToolError("unavailable", "Can't reach GitHub (offline?)") from exc
        if response.status_code >= 400:
            raise _error(response)
        return response

    async def _get(self, path: str, **params: Any) -> Any:
        clean = {k: v for k, v in params.items() if v is not None}
        return (await self._request("GET", path, params=clean)).json()

    # -- read --------------------------------------------------------------------------

    async def account(self) -> Account:
        response = await self._request("GET", "/user")
        scopes = response.headers.get("X-OAuth-Scopes", "")
        return Account(
            login=response.json()["login"],
            scopes=[s.strip() for s in scopes.split(",") if s.strip()],
        )

    async def repos(self, query: str | None = None, limit: int = 20) -> list[Repo]:
        data = await self._get(
            "/user/repos",
            sort="updated",
            per_page=100,
            affiliation="owner,collaborator,organization_member",
        )
        needle = (query or "").lower()
        repos = [_repo(r) for r in data if needle in r["full_name"].lower()]
        return repos[:limit]

    async def issues(
        self, repo: str, *, state: str = "open", labels: list[str] | None = None, limit: int = 20
    ) -> list[Issue]:
        data = await self._get(
            f"/repos/{check_repo(repo)}/issues",
            state=state,
            labels=",".join(labels) if labels else None,
            per_page=min(100, limit * 2),  # the endpoint also returns pull requests
        )
        return [_issue(i) for i in data if "pull_request" not in i][:limit]

    async def pulls(self, repo: str, *, state: str = "open", limit: int = 20) -> list[PullRequest]:
        data = await self._get(
            f"/repos/{check_repo(repo)}/pulls", state=state, per_page=limit, sort="updated"
        )
        return [_pull(p) for p in data][:limit]

    async def runs(
        self,
        repo: str,
        *,
        branch: str | None = None,
        status: str | None = None,
        limit: int = 5,
    ) -> list[WorkflowRun]:
        data = await self._get(
            f"/repos/{check_repo(repo)}/actions/runs", branch=branch, status=status, per_page=limit
        )
        return [_run(r) for r in data.get("workflow_runs", [])][:limit]

    async def run(self, repo: str, run_id: int) -> WorkflowRun:
        return _run(await self._get(f"/repos/{check_repo(repo)}/actions/runs/{run_id}"))

    async def failed_logs(
        self, repo: str, *, run_id: int | None = None, tail_lines: int = 80
    ) -> RunLogs:
        """Log tails of the failed jobs of ``run_id`` (default: the latest failed run)."""
        repo = check_repo(repo)
        if run_id is None:
            failed = await self.runs(repo, status="failure", limit=1)
            if not failed:
                raise ToolError("not_found", f"No failed workflow runs in {repo}")
            run = failed[0]
        else:
            run = await self.run(repo, run_id)
        data = await self._get(
            f"/repos/{repo}/actions/runs/{run.id}/jobs", filter="latest", per_page=100
        )
        jobs = [j for j in data.get("jobs", []) if j.get("conclusion") in FAILED_CONCLUSIONS]
        logs = [
            JobLog(
                job_id=job["id"],
                job=job["name"],
                conclusion=job.get("conclusion"),
                failed_step=next(
                    (
                        s["name"]
                        for s in job.get("steps") or []
                        if s.get("conclusion") in FAILED_CONCLUSIONS
                    ),
                    None,
                ),
                log_tail=await self._log_tail(repo, job["id"], tail_lines),
                url=job.get("html_url") or run.url,
            )
            for job in jobs[:MAX_LOG_JOBS]
        ]
        return RunLogs(run=run, jobs=logs)

    async def _log_tail(self, repo: str, job_id: int, lines: int) -> str:
        """The last ``lines`` lines of a job log, without timestamps or colour codes.

        GitHub answers with a redirect to short-lived blob storage; that URL is fetched
        **without** the token, and only the tail is kept while streaming.
        """
        response = await self._request(
            "GET", f"/repos/{repo}/actions/jobs/{job_id}/logs", follow_redirects=False
        )
        tail: deque[str] = deque(maxlen=lines)
        if response.status_code in (301, 302, 303, 307, 308) and "location" in response.headers:
            try:
                async with self._http.stream(
                    "GET", response.headers["location"], headers={"User-Agent": "santro"}
                ) as blob:
                    if blob.status_code >= 400:
                        raise ToolError("unavailable", "GitHub's log storage refused the download")
                    async for line in blob.aiter_lines():
                        tail.append(line)
            except httpx.HTTPError as exc:
                raise ToolError("unavailable", "Couldn't download the job log") from exc
        else:
            tail.extend(response.text.splitlines())
        return "\n".join(_TIMESTAMP.sub("", _ANSI.sub("", line)).rstrip() for line in tail)

    # -- write -------------------------------------------------------------------------

    async def comment(self, repo: str, number: int, body: str) -> Created:
        data = (
            await self._request(
                "POST", f"/repos/{check_repo(repo)}/issues/{number}/comments", json={"body": body}
            )
        ).json()
        return Created(number=number, id=data["id"], url=data["html_url"])

    async def create_issue(
        self, repo: str, title: str, body: str = "", labels: list[str] | None = None
    ) -> Created:
        payload: dict[str, Any] = {"title": title, "body": body}
        if labels:
            payload["labels"] = labels
        data = (
            await self._request("POST", f"/repos/{check_repo(repo)}/issues", json=payload)
        ).json()
        return Created(number=data["number"], id=data["id"], url=data["html_url"])


# ----------------------------------------------------------------------------- mapping


def _error(response: httpx.Response) -> ToolError:
    try:
        detail = str(response.json().get("message", ""))[:200]
    except ValueError:
        detail = ""
    status = response.status_code
    if status == 401:
        return ToolError(
            "permission", "GitHub rejected the token. Run `santro auth github` to replace it."
        )
    if status in (403, 429):
        if response.headers.get("X-RateLimit-Remaining") == "0" or status == 429:
            return ToolError("unavailable", "GitHub's rate limit is used up; try again later")
        return ToolError("permission", f"The GitHub token isn't allowed to do that ({detail})")
    if status == 404:
        return ToolError("not_found", "Not found on GitHub (or the token can't see it)")
    if status == 422:
        return ToolError("invalid_args", f"GitHub refused the request: {detail}")
    return ToolError("unavailable", f"GitHub error {status}")


def _repo(r: dict[str, Any]) -> Repo:
    return Repo(
        full_name=r["full_name"],
        private=bool(r.get("private")),
        default_branch=r.get("default_branch") or "main",
        open_issues=int(r.get("open_issues_count") or 0),
        updated_at=r.get("updated_at") or "",
        url=r["html_url"],
    )


def _issue(i: dict[str, Any]) -> Issue:
    return Issue(
        number=i["number"],
        title=i["title"],
        state=i["state"],
        author=(i.get("user") or {}).get("login", ""),
        labels=[label["name"] for label in i.get("labels") or [] if isinstance(label, dict)],
        comments=int(i.get("comments") or 0),
        updated_at=i.get("updated_at") or "",
        url=i["html_url"],
    )


def _pull(p: dict[str, Any]) -> PullRequest:
    return PullRequest(
        number=p["number"],
        title=p["title"],
        state=p["state"],
        author=(p.get("user") or {}).get("login", ""),
        draft=bool(p.get("draft")),
        head=(p.get("head") or {}).get("ref", ""),
        base=(p.get("base") or {}).get("ref", ""),
        updated_at=p.get("updated_at") or "",
        url=p["html_url"],
    )


def _run(r: dict[str, Any]) -> WorkflowRun:
    return WorkflowRun(
        id=r["id"],
        workflow=r.get("name") or "",
        status=r.get("status") or "",
        conclusion=r.get("conclusion"),
        branch=r.get("head_branch"),
        sha=(r.get("head_sha") or "")[:12],
        event=r.get("event") or "",
        created_at=r.get("created_at") or "",
        url=r.get("html_url") or "",
    )
