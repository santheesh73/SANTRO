# Proactive Santro: watchers, briefs, notifications

The proactive engine (`core/santro/proactive/`) runs **watchers** on a schedule, composes
**morning and evening briefs** from **sections**, and routes everything as `Notification`s
(contract §3/§5). The SDK is contract §7: `santro.proactive.sdk`.

```
APScheduler (SQLite job store: SANTRO_HOME/scheduler.db)
  ├─ watcher:<name>   every interval_s ─► Watcher.check(ctx) ─► NotificationDraft[] ─┐
  └─ brief:<kind>     at HH:MM local   ─► BriefRunner (sections in order) ─► run ────┤
                                                                                     ▼
                         NotificationRouter: dedupe · priority × quiet hours × presence
                         → app (always) · voice (spoken) · telegram (the bot sends it)
```

## Writing a watcher (example: `watchers/jobs.py`)

```python
from santro.proactive.sdk import NotificationDraft, Watcher, WatcherContext

class JobsWatcher(Watcher):
    name = "jobs"                 # matches settings.watchers.jobs
    default_interval_s = 3600     # used if settings has no interval_s

    async def check(self, ctx: WatcherContext) -> list[NotificationDraft]:
        cfg = ctx.settings.watchers.jobs
        seen = set(await ctx.state.get("seen", []))
        drafts = []
        for job in await fetch_jobs(ctx.http, cfg.feeds):   # ctx.http: shared httpx client
            if job.id in seen:
                continue
            drafts.append(NotificationDraft(
                kind="job", title=job.title, body=job.company, priority="normal",
                link=job.url, dedupe_key=f"job:{job.id}",
            ))
        await ctx.state.set("seen", [*seen, *(d.dedupe_key[4:] for d in drafts)][-500:])
        return drafts
```

- **Placement and scheduling:** put one `Watcher` subclass per module in
  `santro/proactive/watchers/`. It runs while `settings.watchers.<name>.enabled`, every
  `interval_s`, and settings changes reschedule it immediately.
- **Time limit:** `check` gets 60 s; a watcher that throws is logged and skipped.
- **Dedupe:** the engine drops any draft whose `dedupe_key` was already delivered.
- **State:** `ctx.state` is persistent JSON key-value storage, private to your plug-in.
- **Tools:** `ctx.call_tool(name, **args)` runs **read-tier** tools only (others raise
  `PermissionError`). It returns parsed JSON when the tool returns JSON.
- **First run:** record what exists and notify only about new items, as the built-in watchers do
  with `watchers/_common.unseen`. Otherwise enabling a watcher floods the user.

## Writing a brief section (`briefs/sections/<name>.py`)

```python
from santro.proactive.sdk import BriefContext, BriefSection

async def build(ctx: BriefContext) -> BriefSection | None:
    if ctx.kind == "evening":
        return None                                     # skip this section
    temp = await fetch_temp(ctx.http, ctx.settings.user.latitude, ctx.settings.user.longitude)
    return BriefSection(
        name="weather", title="Weather",
        lines=[f"{temp}°C in {ctx.settings.user.city}"],
        speakable=f"It's {temp} degrees.",              # 1–3 short sentences
    )
```

- **Order:** sections run in `settings.briefs.sections` order (default `weather, calendar,
  email, github, jobs, todos`).
- **Missing or broken sections:** a section that isn't installed is skipped. One that fails
  or takes more than 20 s is logged and skipped, and the brief still goes out.
- **Context:** `ctx.now` is timezone-aware in `[user] timezone`, and `ctx.kind` is `"morning"` or
  `"evening"`.
- **Output:** the brief text is a greeting plus each section's title and lines. The spoken
  version is the greeting plus each section's `speakable`.

### Built-in sections

| Section | Shows | Needs (skipped otherwise) |
|---|---|---|
| `greeting` | "Good morning, Santheesh" and the date; replaces the built-in opening line | – |
| `weather` | now, low–high, chance of rain (morning: today; evening: tomorrow), from Open-Meteo (free, no key) | `[user] city`, or `latitude` + `longitude` |
| `calendar` | today's (evening: tomorrow's) events | `santro auth google` |
| `email` | unread mail from the last day, VIP senders (`[watchers.email_vip] senders`) first with ★ | `santro auth google` |
| `github` | latest CI result and open pull requests per repo | `[watchers.github_ci] repos` (+ `santro auth github`) |
| `jobs` | matching postings new since the last brief | `[watchers.jobs] enabled` + `feeds` |
| `todos` | open todos, overdue and due ones first | the `notes` tool server |
| `focus` | one suggestion: the most urgent todo in your longest free slot (09:00–18:00) | open todos |

Every built-in section is read-only (read-tier tools, or a plain GET) and makes no request at all
when its source isn't set up. A sample morning brief, rendered from fake data, is in
`core/tests/proactive/sample_morning_brief.md`.

## Delivery rules

| Priority | App | Spoken (voice running) | Telegram (enabled + chat id) |
|---|---|---|---|
| high | ✓ | ✓, even in quiet hours | ✓ |
| normal | ✓ | briefs only, not in quiet hours, ≤ 1 per 10 min | only if you're away (no app open) and not in quiet hours |
| low | ✓ | – | – |

`Notification.delivered_via` lists the channels. **The Telegram bot (`santro telegram`) sends a
notification when it sees `"telegram"` in `delivered_via`** on the WebSocket `notification`
event. The core never talks to Telegram itself.

## Built-in watchers

| Watcher | Needs | Fires | Priority |
|---|---|---|---|
| `github_ci` | `santro auth github`, `[watchers.github_ci] repos` | a newly completed run that failed or timed out | high on main/master/trunk/develop, otherwise normal |
| `email_vip` | `santro auth google`, `[watchers.email_vip] senders` | new unread mail from those senders (last 2 days) | high; only sender, subject and a 140-character snippet |
| `calendar` | `santro auth google`, `[watchers.calendar] enabled` | `lead_minutes` before each timed event (checked every 60 s) | high |
| `jobs` | `[watchers.jobs] feeds` (RSS, Atom or JSON Feed URLs) | a new posting matching any `keywords` and any `locations` ("Remote" also matches WFH); each URL once; the first check reports at most 5 | high if the title has 2+ keywords, otherwise normal |

If an account isn't connected, the watcher logs that once and stays quiet.

## Schedules and restarts

Briefs fire at `[briefs] morning_time` / `evening_time` in `[user] timezone`. Jobs live in
`SANTRO_HOME/scheduler.db`, so a brief missed while the PC was asleep still fires on wake, up to 3
hours late. Missed watcher runs collapse into one. Set `SANTRO_PROACTIVE=0` to run the core
without the scheduler; on-demand briefs still work.
