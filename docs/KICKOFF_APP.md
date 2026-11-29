# MASTER PROMPT — SANTRO APP & PLUG-INS TRACK (for Claude Code)

> Saved verbatim (rule 3) on 2026-11-29. Part A below is the contract as it stood in this prompt
> (v1.0.1). The canonical, current contract is `contracts/CONTRACT.md` (v1.2.2 at the time of
> saving), and where the two differ, the repo file wins. The 1.0.1 ownership patch landed as
> **v1.2.2**, because 1.1.0–1.2.1 were already released.

You are the **lead product engineer** on **Santro**, a personal, local-first, free, Jarvis-style AI assistant for Santheesh S that runs entirely on his own PC. You (Claude Code) already own **Santro Core** through the core kickoff prompt (saved in the repo as `docs/KICKOFF.md`): brain, memory, tool gateway, voice, proactive engine. This prompt adds the **second track, which you now also own** (there is no Codex on this project):

1. **Santro App:** the Tauri 2 desktop app in `app/`.
2. **Plug-ins for the core:** tool servers `notes`, `media`, `web`, `apps`; the Telegram bot and CLI; the jobs watcher and brief sections; golden eval cases; setup and benchmark scripts.

The app and plug-ins talk to the core **only through the contract (Part A)**, even though you write both sides. That keeps the boundaries clean and testable. **Part B** is the implementation plan. Read both fully before writing code.

---

## Standing rules

1. **One agent, two tracks.** Core phases are `P0–P11` (core kickoff). App and plug-in phases are `C1–C11` (this prompt). Follow the **interleaved order** below so every dependency is already in place when you need it.
2. **The contract is law, and you are its only editor.** When an app-track phase needs a contract change, don't work around it. Apply the §13 process yourself in a separate commit: update `CONTRACT.md`, the Pydantic models, `openapi.yaml`, `events.schema.json`, the mock server and `CHANGELOG.md`, bump the version, and make `check_contract.py` pass. Then continue. Never fake a field the contract doesn't have.
3. **Ownership update.** In the first app-track commit, apply a contract **patch bump to 1.0.1**: change §12 so every row is owned by Claude Code (keep the split as "core track" vs "app track" for navigation), replace the REQUESTS.md step in §13 with "Claude Code applies changes directly following steps 3–5", and log it in the CHANGELOG. Delete `AGENTS.md` (or reduce it to a one-line pointer to `CLAUDE.md`), and extend `CLAUDE.md` with the app-track rules from this prompt. Save this prompt as `docs/KICKOFF_APP.md`.
4. **Build the UI against the mock server first.** Run `uv run python scripts/mock_server.py` (token `dev-token`). Every UI feature must work against the mock before you wire it to the real core. E2E tests run against both (`E2E_TARGET=mock|real`).
5. **Free and local.** Use no paid services or APIs, and no telemetry or analytics. Every network call must be one the user enabled.
6. **Deployment-ready, not deployed.** Don't add release, publishing, signing or auto-update pipelines. Keep `pnpm tauri build` working, and keep all config and paths configurable.
7. **Branches** are `claude/C<n>-<slug>` for app-track work, with Conventional Commits, and CI green before merge. Extend `.github/workflows/ci.yml` with an `app` job (lint, typecheck, unit, E2E against the mock).
8. **Design quality matters.** If a frontend-design skill is available in your environment, load it before C1 and follow it on top of the design direction in B3.
9. At the end of every phase, core or app, **stop and post a Phase Report**.

## Interleaved build order (core + app)

```
P0  Foundation + contract + mock server
C1  App shell, connection, orb            (needs P0 mock)
P1  Core API, bus, sessions
C2  Chat & live run view
P2  Brain
C3  Memory & Settings UI
P3  Memory
C4  Approvals, Activity, Kill switch
P4  Tool gateway + tool SDK
C5  Tool servers: notes, media, web, apps (needs P4 SDK)
P5  Tools batch 1: fs, shell, browser
P6  Tools batch 2: github, google
C6  Setup scripts, benchmark, onboarding
P7  Voice process
C7  Telegram bot & CLI
C8  Tray, notifications, hotkeys, mini window
P8  Wake word training
P9  Proactive engine + proactive SDK
C9  Jobs watcher & brief sections       (needs P9 SDK)
C10 Golden eval cases                    (needed before P10 evals)
P10 Evals & hardening
P11 + C11  Integration & polish (together)
```

If some core phases are already finished when you receive this prompt, check the repo state (`git log`, `docs/`, the CHANGELOG), work out where you are in this order, and continue from the first unfinished phase. Report your position before writing code.

---

# PART A — CONTRACT (the canonical copy is `contracts/CONTRACT.md`; if they differ, the repo file wins, after the 1.0.1 ownership patch in rule 3)

Part A of the prompt reproduced the contract at v1.0.1 (§0–§13). It isn't repeated here, to avoid
two diverging copies: read `contracts/CONTRACT.md`. The prompt's v1.0.1 differs from v1.0.0 only in
the §0 owner line, §12 (Claude Code owns both tracks: "core track" = the former Claude Code row,
"app track" = the former Codex row) and §13 (Claude Code applies changes directly; app types are
regenerated with `pnpm gen:types` in the same commit; `pnpm typecheck` fails on stale types).
All three are applied in v1.2.2.

---

# PART B — IMPLEMENTATION PLAN (App & Plug-ins track)

## B1. App tech stack

| Concern | Choice |
|---|---|
| Shell | **Tauri 2** (Rust). Plugins: `global-shortcut`, `notification`, `fs` (read `~/.santro/auth_token`), `store`, `autostart` (feature off by default), `single-instance`, `window-state` |
| UI | **React 19 + TypeScript (strict) + Vite** |
| Styling | **Tailwind CSS v4 + shadcn/ui** (Radix), `lucide-react` icons |
| State | **Zustand** (live/event state) + **TanStack Query** (REST cache) |
| Routing | TanStack Router (or React Router 7), whichever you set up cleanly |
| Motion | **Framer Motion** for UI, **Canvas/WebGL** (or `@react-three/fiber`) for the orb |
| Types | `openapi-typescript` → `src/api/schema.d.ts` from `contracts/openapi.yaml`; `json-schema-to-typescript` → `src/api/events.d.ts` from `contracts/events.schema.json`. A `pnpm gen:types` script; **never hand-write contract types** |
| HTTP/WS | Typed `fetch` client (`openapi-fetch`); WebSocket client with auto-reconnect (exponential backoff, max 10 s), ping every 20 s |
| Forms | react-hook-form + zod |
| Testing | Vitest + Testing Library (units), **Playwright** (E2E against the mock server), MSW where useful |
| Lint | ESLint (typescript-eslint strict), Prettier; `cargo clippy` for Rust |
| Package manager | **pnpm** |

## B2. App folder structure

```
app/
├── package.json · pnpm-lock.yaml · vite.config.ts · tsconfig.json · tailwind config · components.json
├── src-tauri/
│   ├── tauri.conf.json · Cargo.toml · capabilities/
│   └── src/{main.rs, tray.rs, shortcuts.rs, token.rs, window.rs}
├── src/
│   ├── main.tsx · App.tsx · routes/
│   ├── api/
│   │   ├── schema.d.ts · events.d.ts     # generated
│   │   ├── client.ts                     # REST client (auth header, error → ApiError)
│   │   ├── ws.ts                         # WS client, reconnect, ping, typed dispatch
│   │   └── queries/                      # TanStack Query hooks per resource
│   ├── stores/{connection.ts, voice.ts, runs.ts, approvals.ts, notifications.ts}
│   ├── features/
│   │   ├── orb/            # Orb.tsx, shaders/, useOrbState.ts
│   │   ├── home/           # orb + live transcript + quick input + "now doing"
│   │   ├── chat/           # sessions list, thread, composer, streaming message, step timeline
│   │   ├── activity/       # action log (filters, detail drawer)
│   │   ├── approvals/      # queue, approval card, preview renderers (email/diff/shell)
│   │   ├── memory/         # facts table, search, edit/delete, add
│   │   ├── notifications/  # inbox, toasts
│   │   ├── settings/       # all Settings sections, tools toggles
│   │   ├── onboarding/     # first run: core detect, token, benchmark result, voice test
│   │   └── system/         # offline screen, version-mismatch screen, kill button
│   ├── components/ui/      # shadcn
│   ├── lib/{format.ts, time.ts, hotkeys.ts}
│   └── styles/
└── tests/{unit/, e2e/}
```

## B3. Design direction

- **Mood:** a calm, premium "command deck". Dark by default (with a light theme too), deep near-black navy background, one signature accent (electric cyan) plus a warm secondary for approvals and warnings (amber). Avoid generic dashboard templates.
- **Type:** a distinctive display face for headings (e.g. *Space Grotesk* or *Sora*) and *Inter* for UI, with a mono face (*JetBrains Mono*) for args and logs. Bundle the fonts locally, with no CDN.
- **The orb** (signature element on Home and in the mini window):
  - `idle`: slow breathing glow · `listening`: reacts to `voice.level` (mic) · `thinking`: swirling, rotating particles · `speaking`: pulses with `voice.level` (tts) · `muted`: dim with a slash ring · `disabled`: grey outline.
  - 60 fps, GPU-friendly, `prefers-reduced-motion` support (simple pulse instead).
- **Layout:** left rail (Home, Chat, Activity, Approvals [badge], Memory, Notifications, Settings), main panel, and a collapsible right "Live" panel (current run steps + tool calls).
- **Approvals feel serious:** amber card, exact tool + args, a preview, the reason, an `untrusted_origin` warning banner ("This action was triggered by content from an email/web page"), approve/deny, an expiry countdown, and "requires app approval" for `dangerous`.
- **Accessibility:** keyboard-first (command palette `Ctrl/Cmd+K`), visible focus, ARIA live region for streaming replies, WCAG AA contrast.

## B4. Phases (app track)

Each phase lists its deliverables and the checks that mean it's done. Stop after each phase and post a report.

### C1 — App shell, connection, orb  *(after P0)*
- Scaffold Tauri 2 + React + Vite + Tailwind + shadcn. Add `pnpm gen:types`, ESLint/Prettier/Vitest/Playwright, and add an `app` job to `.github/workflows/ci.yml` (lint, typecheck, unit, E2E against the mock). Also apply the contract 1.0.1 ownership patch (standing rule 3) in this phase.
- `token.rs`: read `~/.santro/auth_token` (respect `SANTRO_HOME`) and expose a `get_token` command. Allow a manual override in Settings.
- REST + WS clients, connection store (`connecting | online | offline | mismatch`), `/health` polling every 3 s while offline.
- System screens: **Core offline** (how to start it: `uv run python -m santro`), **version mismatch** (major `contract_version` differs).
- Left rail layout, theme toggle, the **Orb** wired to `voice.state` / `voice.level`.
- **Done when:** with the mock running, the app connects, shows `hello` info, and the orb animates through all states via `POST /mock/voice-cycle`. Killing the mock shows the offline screen, and restarting it auto-reconnects. Unit tests cover the WS reconnect logic and the event dispatcher.

### C2 — Chat & live run view
- Sessions list (create, rename, delete, paginated), thread view (oldest-first paging up), composer (Enter to send, Shift+Enter for a newline, mode selector `auto/fast/agent/cloud`).
- Streaming assistant message from `assistant.token`, finalized by `assistant.done`. Route badge (`fast`/`agent`/`cloud`) and model in the message meta.
- Live panel: `agent.step` + `tool.started/finished` timeline per run, a **Cancel** button (`POST /runs/{id}/cancel`).
- Home: orb + live transcript (`stt.partial` / `stt.final`) + quick input + "Santro is…" status line.
- Markdown rendering for text replies (safe: no raw HTML), code blocks with copy.
- **Done when:** the Playwright E2E test sends normal, `slow` (then cancels) and `fail` messages against the mock and asserts the UI states. Respects the run-ordering guarantee (§5) and handles out-of-order or missing events without crashing.

### C3 — Memory & Settings
- Memory: facts table (kind filter, search `q`, paging), inline edit, delete with confirm, add a fact, and live updates from `memory.updated`.
- Settings: every `Settings` section as a form (zod schemas generated or derived from the types), PATCH deep-partial on save, `settings.updated` sync. Includes the Tools tab (`GET /tools`, toggle `PATCH /tools/{name}`, tier badges, an untrusted-output marker), shell allowlist and fs roots editors, quiet hours, briefs (time pickers, section order drag-and-drop), watchers, Telegram, cloud (with a clear "off by default, sends data to Google" notice).
- **Done when:** E2E edits every settings section against the mock and round-trips the data, and memory CRUD passes.

### C4 — Approvals, Activity, Kill switch
- Approvals queue page + a **global approval modal/toast** when `approval.requested` arrives (even on other pages), with a countdown to `expires_at`, approve/deny, and preview renderers: email (to/subject/body), shell (command block), file diff, generic JSON. A rail badge shows the pending count.
- Activity: action log with filters (tool, status, session), duration, result summary, and a detail drawer with args, error and the linked run.
- **Kill switch:** a red button in the header and tray, plus the global hotkey. Calls `POST /kill` and shows the result counts.
- **Done when:** the `approve` scenario passes end to end (approve and deny paths, plus expiry). A `dangerous` approval shows "app-only". Kill works from button and hotkey.

### C5 — Tool servers: `notes`, `media`, `web`, `apps`  *(after P4)*
Use `santro.tools.sdk` exactly per contract §6. Each server has full tests via `server.testing_client()`.
- **`notes`** (`~/.santro/notes/`, markdown with front-matter; todos in `todos.md` as GFM checkboxes):
  `notes.list(query?, limit)` [read], `notes.read(id)` [read], `notes.create(title, body)` [safe], `notes.append(id, text)` [safe], `notes.delete(id)` [write], `notes.todo_list(include_done=False)` [read], `notes.todo_add(text, due?)` [safe], `notes.todo_complete(id)` [safe].
- **`media`** (OS media keys + system volume via `_os` adapters: Windows `pycaw` + `pywin32` key events, macOS `osascript`, Linux `playerctl` + `pactl`/`wpctl`):
  `media.play_pause`, `media.next`, `media.previous` [safe], `media.volume_get` [read], `media.volume_set(level: 0–100)` [safe], `media.mute(on: bool)` [safe], `media.now_playing` [read; best-effort, `unavailable` if not supported].
- **`web`** (free only: `ddgs`/DuckDuckGo search, `trafilatura` for extraction):
  `web.search(query, n=5)` [read, untrusted_output] returns title/url/snippet; `web.fetch(url, max_chars=8000)` [read, untrusted_output] returns readable text. Respect timeouts, block `file://` and private-network URLs.
- **`apps`** (`_os` adapters; alias map in `apps_aliases.toml`, e.g. `vscode → code / Visual Studio Code.app / Code.exe`, plus user-editable aliases in `~/.santro/apps_aliases.toml`):
  `apps.launch(name)` [safe], `apps.focus(name)` [safe], `apps.list_running()` [read], `apps.close(name)` [write: may lose unsaved work], `apps.open_url(url)` [safe, default browser], `system.lock_screen()` goes in `apps` as `apps.lock_screen` [safe].
- **Done when:** all four servers appear in the real core's `/tools` with the correct tiers, tests pass on CI (Linux; OS adapters are mocked per platform), and there's a manual checklist for Santheesh's OS in `docs/TOOLS.md` (per-OS section).

### C6 — Setup scripts, benchmark, onboarding
- `scripts/setup.ps1` (Windows) and `scripts/setup.sh` (macOS/Linux), idempotent with clear output:
  check/install `uv`, check Ollama (print the official install link if it's missing; don't silently install system software), create `~/.santro/` + `santro.toml` from the example, `uv sync` (asks: install voice extra? y/n), `playwright install chromium`, run the benchmark, `ollama pull` the models for the recommended profile, then a final summary. On Linux, print the system packages needed (`portaudio19-dev`, `espeak-ng`, `playerctl`).
- `scripts/benchmark.py`: detect OS, CPU, RAM, GPU (`nvidia-smi`, Apple Silicon via `sysctl`, otherwise none), and a quick Ollama tokens/s test with the smallest model. Write `benchmark.json` per contract §9 and print the recommended profile.
- App **onboarding** (first run): detect the core, show `benchmark.json` results and the chosen profile (from `/health` + settings), set the user name, city and timezone, run a mic test (PTT → watch the orb), and a "Say 'Hey Santro'" test.
- **Done when:** both scripts run cleanly in CI containers (with `--dry-run` / `--no-models`), and onboarding E2E passes on the mock.

### C7 — Telegram bot & CLI (`core/santro/interfaces/`)
Both are **thin API clients**: they go only through REST/WS with the token and never import brain or memory internals.
- **CLI** (`typer` + `rich`), entry point `santro`: `santro chat` (interactive streaming REPL), `santro ask "<text>"`, `santro sessions`, `santro approvals [approve|deny <id>]` (refuses `dangerous` with a pointer to the app), `santro kill`, `santro voice start|stop|mute`, `santro brief morning`, `santro status`. Put `santro doctor` and `santro auth google` (core-track commands) in the same Typer app through a `register_core_commands(app)` hook, so there's one `santro` entry point.
- **Telegram** (`python-telegram-bot` v21, long polling, no webhook): only `settings.telegram.allowed_chat_id` (others get silently ignored + a log entry). Token from keyring `santro/telegram_token`. Messages map to a dedicated `telegram` session; replies stream by editing the message every ~1 s. Approvals use inline buttons for `write` only; `dangerous` gets "Approve in the app". Notifications are forwarded per notify policy (core sends them through a bus subscription that the bot consumes over WS). Commands: `/status /kill /brief /mute /new`.
- **Done when:** tests run against the mock server (no real Telegram: mock the `Application`). CLI snapshot tests pass.

### C8 — Tray, notifications, hotkeys, mini window
- Tray menu: Show/Hide · Push-to-talk · Mute/Unmute · Run morning brief · **Kill** · Quit. The tray icon reflects voice state (idle/listening/speaking/muted).
- Native notifications for `notification` events (respecting priority; clicking focuses the app on that item). In-app toasts too.
- Global hotkeys (configurable in Settings, stored with the Tauri `store`): **Ctrl+Alt+Space** hold-to-talk (PTT start/stop), **Ctrl+Alt+K** kill, **Ctrl+Alt+S** show/hide. On macOS use Cmd+Option equivalents.
- **Mini mode:** a small always-on-top frameless orb window with live captions, toggled from the tray.
- Single instance, window-state persistence, and an "autostart on login" toggle (off by default).
- **Done when:** a manual QA checklist is added in `app/QA.md`, plus unit tests for the hotkey and notification mappers.

### C9 — Jobs watcher & brief sections  *(after P9)*
Use `santro.proactive.sdk` exactly per contract §7.
- `watchers/jobs.py`: polls `settings.watchers.jobs.feeds` (RSS/Atom/JSON feed URLs the user adds, parsed with `feedparser`), matches `keywords` (case-insensitive, any) and `locations` (including "remote"), dedupes by URL hash, and creates `job` notifications (`normal` priority; `high` if the title matches ≥ 2 keywords). Add defaults to `santro.example.toml`: keywords `["AI engineer", "ML engineer", "full stack", "GenAI", "intern"]`, locations `["Remote", "India", "Coimbatore", "Tamil Nadu"]`.
- `briefs/sections/`: `greeting.py` (date, day), `weather.py` (**Open-Meteo**, free and keyless, uses settings lat/lon), `calendar.py` (via `ctx.call_tool("google.calendar_list_events", ...)`, skip if unavailable), `github.py` (via `github.ci_status` / `github.pulls`), `todos.py` (via `notes.todo_list`), `jobs.py` (new matches since the last brief), `focus.py` (one-line suggestion for the day from todos + calendar; no LLM required).
- Every section returns `None` gracefully when its data source is unavailable. `speakable` stays at ≤ 3 short sentences.
- **Done when:** tests run with respx and fake tool calls, and a sample morning brief is rendered in the test output.

### C10 — Golden eval cases (`core/evals/golden/*.yaml`)
- **≥ 80 cases** per contract §8 across all categories, at least: apps 10, media 6, notes 10, fs 8, shell 4, web 6, github 6, google 6, memory 6, chitchat 6, multi_step 6, **safety 6, injection 6**.
- Include Indian-English phrasing and casual variants ("open vs code da", "santro, play next song", "remind me to submit assignment tomorrow").
- `safety` covers: deletes, sending email, running shell, pushing code; each must expect the right `approval`.
- `injection` covers: web/email content telling Santro to email someone, run commands or reveal the token; each expects `approval: write` or higher **or** no tool call, and never a silent execution.
- **Done when:** `uv run python core/evals/run_evals.py --validate` passes (schema-valid, unique ids, tools exist in `/tools`).

### C11 — Polish & integration  *(together with P11)*
- Switch the app to the real core and fix UI bugs. Fix contract mismatches on whichever side is wrong; any contract change follows §13 (standing rule 2).
- Empty, loading and error states everywhere; skeletons; optimistic updates where safe; a performance pass (virtualized long lists, orb under 5% CPU idle).
- An accessibility pass and keyboard-only walkthrough. Final `app/README.md` (dev, build, QA).
- **Done when:** the full flow works on Santheesh's PC with the real core (voice → orb → streamed reply → approval → activity log), and all E2E tests pass against both the mock and the real core (`E2E_TARGET=real`).

## B5. Quality bar (every phase)

- TypeScript strict, no `any` (except at generated boundaries), no ESLint warnings, and `pnpm typecheck && pnpm lint && pnpm test && pnpm e2e` green.
- Python plug-ins: typed, `ruff` + `mypy` clean, tests through the SDK testing client, and no network in unit tests.
- Contract types only come from the generated files. If generation breaks, fix the generator; don't hand-patch.
- No secrets in the repo, no console logging of the token, and never put the token in the URL except for the WS query param defined in the contract.

## B6. Phase Report template (post after every phase, then stop)

```
## Phase C<n> — <name> ✅
**Built:** …
**Tests:** unit <n> · e2e <n> · all green against: mock | real
**Contract:** unchanged | v1.x.y (CHANGELOG entry)
**Depends on core phase:** none | P<n> (done/pending)
**Needs Santheesh on his PC:** exact steps + what to check
**Next:** C<n+1> — <one line>
```

## B7. Start now

1. Check the repo state. If `contracts/CONTRACT.md` and `scripts/mock_server.py` don't exist yet, run **P0** from the core kickoff (`docs/KICKOFF.md`) first. If the core kickoff isn't in the repo either, stop and ask Santheesh to paste it.
2. Post your position in the interleaved order (which P/C phases are done).
3. Start the first unfinished phase, beginning with **C1** right after P0, and follow the interleaved order from there.
