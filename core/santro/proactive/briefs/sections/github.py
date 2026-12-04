"""``github``: the latest CI result and open pull requests for ``[watchers.github_ci] repos``."""

from __future__ import annotations

from santro.proactive.briefs.sections._util import plural, safe_call, speakable
from santro.proactive.sdk import BriefContext, BriefSection

FAILED = {"failure", "timed_out", "startup_failure"}


async def build(ctx: BriefContext) -> BriefSection | None:
    repos = ctx.settings.watchers.github_ci.repos
    if not repos:
        return None
    lines: list[str] = []
    failing: list[str] = []
    open_prs = 0
    reachable = False
    for repo in repos[:5]:
        runs = await safe_call(ctx, "github.ci_status", repo=repo, limit=1)
        pulls = await safe_call(ctx, "github.pulls", repo=repo, state="open", limit=20)
        if runs is None and pulls is None:
            continue
        reachable = True
        short = repo.split("/")[-1]
        if isinstance(runs, list) and runs:
            run = runs[0]
            result = run.get("conclusion") or run.get("status") or "unknown"
            if result in FAILED:
                failing.append(short)
            lines.append(f"{short}: CI {result} ({run.get('workflow', 'workflow')})")
        if isinstance(pulls, list):
            open_prs += len(pulls)
            if pulls:
                lines.append(f"{short}: {plural(len(pulls), 'open pull request')}")
    if not reachable:
        return None
    if failing:
        spoken = speakable(f"CI is failing on {', '.join(failing)}.")
    else:
        spoken = speakable("CI is green.")
    if open_prs:
        spoken = speakable(spoken, f"{plural(open_prs, 'pull request')} open.")
    return BriefSection(name="github", title="GitHub", lines=lines, speakable=spoken)
