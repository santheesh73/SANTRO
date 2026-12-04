"""``github_ci``: failed GitHub Actions runs on ``[watchers.github_ci] repos``."""

from __future__ import annotations

from santro.proactive.sdk import NotificationDraft, Watcher, WatcherContext
from santro.proactive.watchers._common import explain_once, unseen
from santro.tools.integrations.github import FAILED_CONCLUSIONS, GitHub
from santro.tools.sdk import ToolError

MAIN_BRANCHES = frozenset({"main", "master", "trunk", "develop"})


class GithubCiWatcher(Watcher):
    name = "github_ci"
    default_interval_s = 300

    async def check(self, ctx: WatcherContext) -> list[NotificationDraft]:
        repos = ctx.settings.watchers.github_ci.repos
        if not repos:
            return []
        try:
            github = GitHub.from_keyring(ctx.http)
        except ToolError as exc:
            await explain_once(ctx, exc)
            return []
        drafts: list[NotificationDraft] = []
        for repo in repos:
            try:
                runs = await github.runs(repo, limit=10)
            except ToolError as exc:
                await explain_once(ctx, exc)
                continue
            finished = [r for r in runs if r.status == "completed"]
            fresh = set(await unseen(ctx, f"runs:{repo}", [str(r.id) for r in finished]))
            for run in finished:
                if str(run.id) not in fresh or run.conclusion not in FAILED_CONCLUSIONS:
                    continue
                branch = run.branch or "?"
                drafts.append(
                    NotificationDraft(
                        kind="ci",
                        title=f"CI failed: {repo}",
                        body=f"{run.workflow} failed on {branch} ({run.sha[:7]}).",
                        priority="high" if branch in MAIN_BRANCHES else "normal",
                        link=run.url or None,
                        dedupe_key=f"ci:{repo}:{run.id}",
                    )
                )
        return drafts
