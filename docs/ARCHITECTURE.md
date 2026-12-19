# Santro architecture

> Status: **P0–P11 built; app track handed over (C1–C11, `docs/KICKOFF_APP.md`)**. Every phase's "What Pn added" section below
> describes code that exists.

## Big picture

```
                    Santro App (Tauri, Codex)    Telegram bot / CLI
                                 │  REST + WS 127.0.0.1:7777 (token)
┌────────────────────────────────▼───────────────────────────────────────┐
│ santro-core (main process, asyncio)                                    │
│  API (FastAPI) ─ Sessions ─ Router ─ Agent (LangGraph) ─ Tool Gateway   │
│        │                       │           │               │ MCP stdio │
│        └──────────── Event Bus (typed, async pub/sub) ◄────┤           │
│  Memory Manager (working · episodic · semantic · profile)  ▼           │
│  LLM Layer (LiteLLM → Ollama | Gemini)          MCP tool servers       │
│  Proactive Engine (APScheduler · watchers · briefs · notify policy)    │
│  Storage: SQLite (SQLModel + Alembic) · LanceDB · keyring              │
└───────────────┬────────────────────────────────────────────────────────┘
                │ ZeroMQ (PUB/SUB + REQ/REP), localhost
┌───────────────▼──────────────────┐
│ santro-voice (separate process)  │  mic → VAD → wake word → STT · TTS · barge-in · PTT
└──────────────────────────────────┘
```

## What P11 added: integration

| Piece | What it does |
|---|---|
| `scripts/e2e_smoke.py` | Starts the real core as a process on a throwaway `SANTRO_HOME` and a free port, then drives it over REST + WebSocket: fast path + streamed reply, an `fs.write` approval, `/kill` during a pending `dangerous` approval, a morning brief. It checks every run's event order. `--fake` uses a scripted model (CI, all three OSes); without it, your models. `--serve` keeps a scripted core running for the app's e2e tests. |
| `santro.brain.fake_llm.FakeScript` / `ScriptedFakeLLM` | `SANTRO_LLM_PROVIDER=fake` + `SANTRO_FAKE_SCRIPT=script.json`: canned answers keyed by a substring of the user's message (tool calls, then a reply; optional delay and route). |
| `docs/integration/` | The app run against the real core: regenerated types, the app's own event validator on real traffic, and a Playwright spec of the app UI. No mismatches. |
| Full-flow test | `tests/voice/test_bridge.py::test_full_flow_what_failed_in_my_last_ci_run`: wake word → STT → agent → `github.ci_status` + `github.ci_logs` → spoken answer, with both actions in the events and `/actions`. |
| Docs | `README.md` quick start, `docs/SECURITY.md`, `docs/TROUBLESHOOTING.md`. |

## What P10 added: evals and hardening

| Piece | What it does |
|---|---|
| `core/santro/modes/` | Voice modes: presets, user overrides, voice resolution per engine (`registry.py`), switching, persisting and `mode.changed` (`manager.py`), the style overlays and mode lines (`wording.py`, `lines.toml`). Guide: `docs/features/voice-modes/README.md`. |
| `core/evals/run_evals.py` | Runs `golden/*.yaml` (contract §8) through the real core in-process (throwaway `SANTRO_HOME`, simulated tools, approvals auto-approved). Grades route, tools, approval tier and reply; writes `report.md` with pass rate by category, a routing confusion table, latency p50/p95 and failures. `--fake` uses an oracle model that replays each case's expected answer (CI). Guide: `docs/EVALS.md`. |
| `santro.api.schemas.evals` | `EvalCase` mirrors §8, including `fixtures` (contract 1.2.0, REQ-002). |
| `santro.storage.backup` | `santro.db` → `backups/santro-<UTC>.db` on every start, before migrations (SQLite online backup); the newest 5 are kept. |
| `santro.app.stop_within` | Each subsystem's shutdown gets 10 s; a hung or failing one is logged and skipped, so the database is always closed cleanly. uvicorn gives open WebSockets 5 s to close. |
| Voice supervision | The restart budget (3 tries: 1 s, 5 s, 30 s) is no longer refilled by a restart that comes back up, only by a manual start or 2 minutes of stable running; `voice.jsonl` now rotates (5 MB × 3). Tool servers were already supervised with exponential backoff (P4). |
| `santro doctor` (`santro.observability.doctor`) | Checks home and disk, settings, database integrity, Ollama and models, keyring, port 7777, microphone (in a child process) and voice models; prints the fix for each problem; `--json` for the app; exit 1 on any failure. |

## What P9 added: the proactive engine

```
APScheduler (SQLite jobstore) ─► ProactiveEngine.fire(job) ─┬─ watcher:<name> ─► Watcher.check ─► drafts ─┐
                                                            └─ brief:<kind> ─► run (BriefBrain) ─► brief ─┤
                              NotificationRouter (dedupe, priority × quiet hours × presence, rate limit) ◄┘
                              → NotificationStore (app) · VoiceBridge.say (voice) · "telegram" for the bot
```

| Module | Responsibility |
|---|---|
| `proactive.sdk` | Contract §7: `Watcher`, `WatcherContext` (settings, http, log, per-plug-in state, read-only `call_tool`), `NotificationDraft`, `BriefContext`, `BriefSection`. |
| `proactive.notify` | `NotificationRouter` (channels by priority, quiet hours, presence, 10-minute speech limit) and `Presence` (open app WebSockets). |
| `proactive.scheduler` | APScheduler + `SANTRO_HOME/scheduler.db`; reconciles jobs with settings, keeps unchanged ones (and their missed runs). |
| `proactive.engine` | Discovers watchers, schedules watchers and briefs, runs them, reschedules on `settings.updated`. |
| `proactive.watchers.{github_ci,email_vip,calendar}` | Built-in watchers on the P6 clients (baseline on first run, `dedupe_key` per item). |
| `proactive.briefs.runner` | Composes sections in order (skipping missing/broken ones); `BriefBrain` replies, stores the `brief` notification, speaks it. |

Plug-in guide for Codex (C9): `docs/PROACTIVE.md`.

## What P8 added: wake-word training

```
Piper (≈1,000 speakers, speeds) ─► phrases ─┐                     ┌─► MLP (numpy, Adam)
near misses · cut-off positives · speech ───┼─► augment ─► openWakeWord ─┤   + hard-negative mining
conversation crops · noise · your audio ────┘   (gain, reverb,  features  └─► ONNX ─► streamed eval
                                                  noise, timing)  (16 × 96)        ─► hey_santro.onnx
```

`models/wakeword/train_hey_santro.py` (CLI) runs `voice.training.pipeline`. The trained model
is evaluated by the **live** detector (`voice.wakeword.WakeWordDetector`), streamed in 80 ms
chunks, and installed only if recall and false wakes per hour meet the limits. Guide:
`models/wakeword/README.md`.

## What P7 added: voice

```
core (santro.voice_bridge)                          voice process (python -m voice, core/voice/)
 VoiceBridge ── spawn + token ─────────────────►  handshake {pub, rep} on stdout
    ├─ REQ ───── configure/start/ptt/speak/… ───►  REP  VoiceServer ─► VoicePipeline
    └─ SUB ◄──── state/level/partial/final/… ───  PUB      │  mic → VAD → wake → STT
 final → "Voice" session message + run (channel voice)     │  TTS → player, barge-in, PTT
 assistant.token → SentenceSplitter → speak ───────────────┘
 approval.requested (voice run) → spoken prompt; "yes"/"no" → approvals.decide(channel="voice")
```

| Module | Responsibility |
|---|---|
| `voice.vad` | Silero VAD (vendored MIT model) on onnxruntime; start/end segmenter with hysteresis. |
| `voice.wakeword` | openWakeWord's streaming feature pipeline on onnxruntime (no tflite/torch); `hey_santro.onnx` or the `hey_jarvis` fallback. |
| `voice.stt` / `voice.tts` | faster-whisper (local files only); Kokoro and Piper; fakes for tests. |
| `voice.capture` / `voice.playback` | sounddevice in/out; 20 ms output blocks so a stop is fast. |
| `voice.bargein` / `voice.ptt` | Echo-safe barge-in state machine; push-to-talk. |
| `voice.pipeline` | The state machine; STT/TTS in worker threads; latency per turn. |
| `voice.ipc` / `voice.server` | Pydantic protocol (shared with the core) and the ZeroMQ server. |
| `voice.models` | What each profile needs; `python -m voice setup` downloads it. |
| `santro.voice_bridge` | Process lifecycle and restarts, event mapping, voice runs, spoken approvals, sentence splitting, settings → `VoiceConfig`. |

User guide and manual test: `docs/VOICE.md`. Contract 1.1.0 (REQ-001) added device selection.

## What P6 added: GitHub and Google

```
github_server ─┐                          ┌─► api.github.com          (PAT, keyring "github_token")
google_server ─┼─► tools.integrations.* ──┼─► gmail / calendar REST   (access token, memory only)
P9 watchers  ──┘   (async httpx clients)  └─► oauth2.googleapis.com   (refresh token, keyring "google_oauth")
santro auth github|google|status|logout ─► validate with a read-only call ─► keyring
```

| Module | Responsibility |
|---|---|
| `config.secrets` | `KeyringSecrets` (get/set/delete, JSON helpers) and the keyring entry names. Moved here from `brain.llm`. Tests swap in an in-memory backend (autouse fixture), so they never touch the real keyring. |
| `tools.integrations.github` | GitHub REST client: repos, issues, pulls, runs, failed-job log tails, comment, create issue; maps HTTP errors to contract codes. |
| `tools.integrations.google` | Installed-app OAuth (PKCE + loopback), token refresh, Gmail search/read/draft/send, Calendar list/create, MIME and time-zone handling. |
| `tools.integrations.auth` | The `santro auth` commands (I/O injectable for tests). |
| `tools.servers.{github,google}_server` | Thin tool wrappers with tiers and argument limits. |

The manual check for the user is in `docs/INTEGRATIONS.md`.

## What P5 added: built-in tool servers

```
ToolRegistry ── MCP stdio ─┬─ fs_server       search · read · list (read) · write · move (write) · delete (dangerous → trash)
                           ├─ shell_server    run (dangerous, untrusted_output): allow-listed argv, no shell
                           └─ browser_server  open · click · fill (safe) · read_page · search (read, untrusted)
                                              · submit (write) · screenshot (read): one Playwright profile
```

| Module | Responsibility |
|---|---|
| `tools.sandbox` | Path containment (`allowed_roots`, `resolve_inside`: `~` expanded, symlinks and `..` resolved before the check, NUL refused), the shell allow-list check, and `run_program` (no shell, own process group, timeout kills the tree, head + tail output truncation). |
| `tools.servers.fs_server` | Files inside `settings.fs.allowed_roots`. Reads are capped at 10 MB and extract PDF/DOCX text; search skips hidden/build folders and never follows symlinks; `delete` moves to `SANTRO_HOME/trash`. |
| `tools.servers.shell_server` | One program from `settings.shell.allowlist`, `cwd` inside the allowed roots, 1–600 s timeout, 8 KB per stream. |
| `tools.servers.browser_server` | Lazily launched Chromium with a persistent profile in `SANTRO_HOME/browser/profile`; screenshots in `SANTRO_HOME/browser/screenshots`. |

The P2 `echo.say` dev tool is gone; tests use their own local tool (`tests/local_tools.py`).

## What P4 added: the Tool Gateway and SDK

```
SantroBrain ─► ToolGateway ─┬─ ToolRegistry ── MCP stdio ─► python -m santro.tools.servers.<name>_server
                            │   (discover, supervise, health-ping, restart with backoff)
                            └─ LocalTools (in-process tools; none built in since P5)
   prepare(): JSON-Schema validation → tier → TaintTracker → Action → Approval (no wait)
   execute(): approval decision → invoke (timeout) → finish Action → <untrusted …> + taint
```

| Module | Responsibility |
|---|---|
| `tools.sdk` | `ToolServer`, `Tier`, `ToolError`, `ToolContext`, `testing_client()` (contract §6) over mcp 2.x `MCPServer`. Tier, `untrusted_output` and the timeout travel in each tool's `_meta.santro`; `ToolError` travels as `[code] message`. |
| `tools.registry` | Discovers `servers/*_server.py`, one supervisor per server (owner-task MCP session, 30 s pings, restart on crash with 1 → 60 s backoff), publishes tools to the catalog, validates arguments with jsonschema, maps errors. |
| `tools.gateway` | The single path to side effects: tier resolution, taint escalation, audited actions, approvals, timeouts, untrusted-output delimiting, per-tool toggles. Two-phase (`prepare`/`execute`) for the graph; `run()` for the fast path. |
| `tools.trust` | `TaintTracker` (argument-level derivation + a side-effect rule), `untrusted_block()`. Serialisable into graph checkpoints. |
| `tools.types` / `tools.local` | `ToolSpec`, `ToolExecutor`, `ToolResult` (moved out of `brain`); in-process dev tools. |
| `tools.examples.bookmarks_server` | The worked example from `docs/TOOLS.md` (not discovered). |

## What P3 added: memory

```
            ┌──────────── recall(query) ─────────────┐        prompt = persona + profile facts
 brain ─────┤ semantic: LanceDB top-6 ≥ threshold     │──────► + memories + summary + last 12 turns
            │ episodic: FTS5 BM25 top-2 (other chats) │
            └─────────────────────────────────────────┘
 run.finished ─► on_run_finished: record episode → refresh rolling summary → memory writer
 memory writer: pre-filter → secret-redacted LLM extraction (JSON) → secret filter →
                profile: upsert by key   ·   semantic: cosine > 0.9 → update, else insert
 /memory/facts edits ─► memory.updated ─► vector index kept in sync (listener)
 ingest folders ─► watchdog (debounced) ─► extract (md/txt/pdf/docx/code) ─► 800/100-token chunks
                ─► content-hash check ─► LanceDB (source_ref = file path)
```

| Module | Responsibility |
|---|---|
| `memory.facts` | The `/memory/facts` rows (SQLite) and `memory.updated` events (from P1). |
| `memory.profile` | Key/value profile facts: normalised snake_case keys, upsert semantics. |
| `memory.embeddings` | `OllamaEmbedder` (`/api/embed`, model = `settings.models.embed`), `HashingEmbedder` (offline, deterministic), `CachedEmbedder` (LRU). Each declares its own recall threshold. |
| `memory.semantic` | LanceDB table per embedding model (`memories_<model>`), upsert via `merge_insert`, cosine search, all calls off the event loop with serialised writes. |
| `memory.episodic` | Finished exchanges in `episodes` + an FTS5 table; safe keyword queries; 90-day window; excludes the current chat. |
| `memory.working` | The last 12 turns verbatim plus a rolling LLM summary of older turns, refreshed in the background. |
| `memory.writer` | Durable-fact extraction (`prompts/memory.md`) with the secret filter and dedupe. |
| `memory.ingest` | Folder watcher and incremental indexer. |
| `memory.manager` | `MemoryManager`: recall, working context, run hook, index sync, ingest lifecycle, re-index on model change, forget on session delete. |

## What P2 added: the brain

```
POST message ─► RunManager task
   └─ SantroBrain.route(ctx)            (before run.started, so the event has the real route)
        Router: forced mode? → FastPath.match (26 intents, regex, < 1 ms)
                → router model JSON {"route"} (1.5 s timeout, fallback agent) | rules on lite
   └─ SantroBrain.handle(ctx)
        fast     → run_tool(intent) or template reply — no LLM at all
        chitchat → recall → one streamed LLM reply, no tools
        agent    → recall → LangGraph: agent ─► prepare ─► approve(interrupt) ─► execute ─► reflect ─┐
        cloud    → same graph on Gemini; falls back to the local model if unavailable  ◄────────┘
   └─ on_finished: Titler (router model; heuristic for fast-path runs)
```

| Module | Responsibility |
|---|---|
| `brain.llm` | `LLMClient`: LiteLLM streaming for Ollama (`ollama_chat/…`, `think: false`) and Gemini (key from the keyring), per-role model routing, timeouts, error mapping (`unavailable` with an `ollama pull` hint, `timeout`), trace rows, a cached Ollama probe for `/health`. LiteLLM runs in offline mode. |
| `brain.fake_llm` | Scripted, deterministic model (`FakeTurn` queues per role, records every call). `SANTRO_LLM_PROVIDER=fake` runs the whole core on it. |
| `brain.fastpath` | 26 intents (apps, URLs, volume, mute, media, time/date/day, todos, notes, lock, desktop, greetings, stop/mute Santro, cancel). Canonical app names, plus the fast-path tool-name table (`FAST_PATH_TOOLS`). |
| `brain.router` | Fast path → router model → `Decision(route, mode)`. A rules heuristic for the lite profile. |
| `brain.context` | Persona (`prompts/persona.md`) + tool rules + voice note + profile facts + memories + history, inside a per-profile token budget (oldest history dropped first). |
| `brain.graph` | The LangGraph agent and its driver: validation retries (≤ 2), taint escalation, approvals via `interrupt`, untrusted-output delimiting, one replan on failure, ≤ 8 tool executions, SQLite checkpoints (deleted when the run ends). |
| `brain.tools` | `ToolExecutor` protocol (P4's gateway implements it), `LocalTools`, the temporary `echo.say` dev tool, and `run_tool` (audited action, approval, timeout, error mapping). |
| `brain.titles` | Auto-titles after the first successful exchange. |
| `brain.brain` | `SantroBrain`, which ties it all together. |

## What P1 added

The real core (`santro serve`, default command) serves every contract §4 endpoint and the §5
WebSocket from SQLite-backed services. The brain, tools, voice and briefs plug in through
documented extension points. Until they land, runs fail cleanly with `unavailable` and `/health`
reports `degraded`.

| Module | Responsibility |
|---|---|
| `santro.app` | `create_app(CoreOptions)`: FastAPI factory. The lifespan starts subsystems in order (paths → logging → token → settings → DB + migrations → bus → services → recovery) and stops them in reverse. |
| `santro.services` | The `Services` container on `app.state.services`, injected via `api.deps`. |
| `santro.api.{auth,errors,pagination,deps}` | Bearer auth (constant-time), `SantroError` → `{"error": ApiError}`, the outermost `ContractMiddleware` (header + JSON 500s), opaque offset cursors. |
| `santro.api.rest.*` | One router per area; signatures mirror the mock so both produce the same OpenAPI. |
| `santro.api.ws` | Hello, bus fan-out, ping/pong, 4401, 60 s idle close (1001), overflow close (1013). |
| `santro.bus` | `EventBus`: non-blocking publish, a bounded queue per subscriber, `voice.level` dropped first, overflow flag. |
| `santro.sessions.manager` | Session and message CRUD, `find_or_create`, recent-turns helper for prompts. |
| `santro.sessions.runs` | `RunManager` + `RunContext` + the `Brain` protocol. Owns the §5 ordering guarantee, cancel, kill and restart recovery. |
| `santro.tools.actions` | The action audit log (`tool.started`/`tool.finished`). |
| `santro.tools.approvals` | Approval lifecycle: request, wait, decide (channel rules), expire (TTL, run end, kill, restart). |
| `santro.tools.catalog` | Tool definitions (registered by P4's registry) plus persisted enable toggles. |
| `santro.memory.facts` | `/memory/facts` store with the profile-key uniqueness rule and `memory.updated` events. |
| `santro.proactive.notifications` | Notification store with `dedupe_key` and `notification` events. |
| `santro.voice_bridge.client` | Voice stub: `available=false` with a reason until P7. |

### Run lifecycle (P1 plumbing)

```
POST /sessions/{id}/messages
  → user Message persisted, RunRow created, run.started published (before the task starts)
  → asyncio task: brain.handle(RunContext)          ← P2 agent / P9 briefs / test brains
       ctx.step() · ctx.start_action() · ctx.request_approval() · ctx.token() · ctx.finish_reply()
  → finally (shielded): settle the run (cancel running actions, expire approvals)
       → partial reply? persist it + assistant.done(meta.interrupted=true)
       → RunRow updated → run.finished (exactly once) → background hooks
```

## What P0 added

| Module | Responsibility |
|---|---|
| `santro.api.schemas` | Pydantic v2 mirror of contract §2–§5 and §9. The only wire-format definitions in Python. Used by the mock server, the real core and `check_contract.py`. |
| `santro.config.paths` | `SANTRO_HOME` layout (contract §0). Nothing else hard-codes a path. |
| `santro.config.token` | `auth_token`: 32 random bytes as hex, `chmod 600`, constant-time comparison. |
| `santro.config.profiles` | `benchmark.json` → profile (contract §9 rule) → default models (contract §10). |
| `santro.config.settings` | Layered settings: defaults → profile → `santro.toml` → `SANTRO__*` env. Deep-partial patches are persisted atomically. |
| `santro.storage` | Async SQLite engine (aiosqlite, WAL, foreign keys), SQLModel tables, Alembic migrations run programmatically at startup. |
| `santro.observability` | structlog JSON logs to `logs/santro.log` (rotated, secrets redacted), console renderer, `TraceRecorder` for per-call model/token/latency rows. |
| `santro.__main__` | `santro init` / `santro paths`. `santro serve` arrives in P1. |
| `scripts/mock_server.py` | Full in-memory implementation of contract §4/§5/§11 for app development. |
| `scripts/check_contract.py` | Generates `contracts/openapi.yaml` + `events.schema.json` and fails CI on drift. |

### Settings layering

```
static defaults (contract models)
  └─ profile defaults: profile ← santro.toml | benchmark.json | "lite";  models ← §10 table
       └─ user layer: SANTRO_HOME/santro.toml          ← PATCH /settings writes only here
            └─ env layer: SANTRO__SECTION__KEY=value    ← never persisted
```

The user layer stores only what the user set. Changing `profile` therefore re-derives every model
the user hasn't pinned.

### Database tables (migration `0001`)

`sessions`, `messages` (cascade with session), `runs`, `actions` (the audit log), `approvals`,
`facts` (a unique `key` per profile fact), `notifications` (with `dedupe_key`), `traces`,
`tool_state` (per-tool enable toggles) and `kv_state` (namespaced persistent key/value store for
watchers). Rows convert to contract models with `to_contract()`. All timestamps are stored in UTC
and returned timezone-aware; naive datetimes are rejected.

### Contract enforcement

1. `santro.api.schemas` is written by hand to match `CONTRACT.md`.
2. `scripts/check_contract.py` regenerates the OpenAPI document (from the app) and the event
   schema (from the discriminated event union). It compares them with `contracts/` and ignores
   presentation-only keys (operation IDs, summaries, descriptions, tags).
3. `core/tests/contract/` is a black-box suite that runs a server on a real loopback port and
   checks every §4 endpoint, the auth and CORS rules, pagination, the error envelope, the
   WebSocket handshake, ping/pong, 4401, fan-out and the §5 run-ordering guarantee. It's
   parametrized over targets: `mock` now, and `core` from P1.
4. `test_contract_files.py` pins the SHA-256 of `CONTRACT.md` and fails on any edit that skips §13.

## Request lifecycle

Input → user `Message` + `run_` → router (fast path → router model → agent/cloud) → recall →
LangGraph agent (plan → act → observe → reflect, max 8 steps) → Tool Gateway (tiers, approvals,
taint) → streamed reply (sentence-split for TTS) → persist messages, actions and traces → memory
writer in the background → `run.finished` exactly once (`try/finally`).

## Decisions

| # | Decision | Why |
|---|---|---|
| D1 | **uv workspace**: root `pyproject.toml` is a virtual workspace, and the package lives in `core/` (`santro-core`). | The kickoff wants `core/pyproject.toml` and also `uv run python scripts/mock_server.py` from the repo root; a workspace gives both. |
| D2 | Exact `==` pins in `core/pyproject.toml`, plus `uv.lock`. CI runs `uv sync --locked`. | Reproducible installs on the user's PC and in CI. |
| D3 | Contract models live in `santro.api.schemas` (a package: `common`, `models`, `requests`, `events`, `benchmark`). `bus/events.py` will re-export from there in P1. | The mock must depend only on contract models. One source of truth for the wire format. |
| D4 | Timestamps serialize with millisecond precision and a `Z` suffix; inputs without a timezone are treated as UTC. | Contract §2 example `2026-11-22T13:20:05.120Z`. |
| D5 | Optional contract fields marked `?` (`Message.meta.route/model/channel`, `ApiError.details`) are **omitted** from JSON when unset, not sent as `null`. Done with `Field(exclude_if=…)`, so the JSON Schema stays typed. | Matches the TypeScript optional (`?:`) semantics. |
| D6 | `PATCH /settings` takes an explicit deep-partial model (`SettingsPatch`) that rejects unknown keys (422). The merged result is validated again before writing. | Typed OpenAPI for the app; never persist an invalid config. |
| D7 | With no `benchmark.json` and no explicit `profile`, the profile is **`lite`**. | It's safe on any CPU-only machine. The app should prompt the user to run `scripts/benchmark.py`. |
| D8 | `models.router = "rules"` means "no router model" (the lite profile's "rules only"). | §10 says "rules only" but `Settings.models.router` is a string. |
| D9 | Default TTS voices: Kokoro `bm_george`, Piper `en_GB-alan-medium`. STT runtime per profile: turbo cuda/float16, balanced auto/int8, lite cpu/int8. | A calm, Jarvis-like voice; the compute types follow §10. |
| D10 | Env overrides use a **double** underscore prefix: `SANTRO__SECTION__KEY`. Process options use a single one: `SANTRO_HOME`, `SANTRO_LOG_LEVEL`. | Keeps the two namespaces from colliding. |
| D11 | The core replaces any `auth_token` shorter than 32 characters (e.g. the mock's `dev-token`) with a fresh random one. The mock accepts `dev-token` **and** whatever is already in `auth_token`. | The real core never runs with a guessable credential, and the app can always read the token from the file. |
| D12 | The core runs Alembic migrations programmatically from `santro/storage/migrations` (no `alembic.ini` needed at runtime). WAL is set right after migrating. | PyInstaller-friendly; WAL persists per database file. |
| D13 | Log redaction: keys matching token/secret/password/api_key/authorization/cookie/credential become `***`. Free-text keys (`body`, `prompt`, `content`, `preview`, `html`) over 200 characters are logged as `<N chars>`. | "Never log secrets or full email bodies." |
| D14 | Error mapping: unknown routes and wrong methods → `not_found` (404); request validation → `validation_error` (422) with `details=[{loc,msg,type}]`; an unhandled crash → `internal` (500) from the outermost ASGI layer, which still adds the `X-Santro-Contract` header. | Every response, errors included, follows §3 and carries the header. |
| D15 | WebSocket: the server accepts first, then closes with 4401 on a bad token, so browsers see the code. A client message that isn't `{"type":"ping"}` gets an `error` event (`validation_error`) and the socket stays open. 60 s of client silence closes with 1001. Slow clients: `voice.level` is dropped first; anything else overflowing a 1000-event queue closes the socket with 1013. | Contract §1/§5 plus backpressure. |
| D16 | `POST /runs/{id}/cancel` returns 404 for an unknown run and 409 for one that already finished. `POST /voice/ptt/start` returns 409 while voice is stopped or muted. | The contract doesn't define these edge cases. |
| D17 | If a run is cancelled after reply tokens were streamed, `assistant.done` is still sent, with the partial text and `meta.interrupted = true`. | §5: "assistant.done omitted only if failed/cancelled before any reply". |
| D18 | Auto-titling emits `session.updated` after `run.finished`, not inside the run's event sequence. | Keeps the run's event stream strictly ordered per §5. |
| D19 | Mock seed: tools span every planned server (`apps, media, notes, web, fs, shell, browser, github, google`) with the tiers the kickoff specifies. Approval scenario: `github.create_issue` (write, voice allowed), or `shell.run` (dangerous, app only) when the message also says "shell"/"dangerous". | Lets the app build every approval UI before the gateway exists. |
| D20 | Work happens on the session branch `claude/charming-brahmagupta-h0lqkl` instead of `claude/P<n>-<slug>`. | This environment only permits pushes to that branch. |
| D21 | Ruff config lives at the repo root (`ruff.toml`) and excludes `*.md`. | Covers `core/` and `scripts/`. Ruff's Markdown formatting once rewrote the code blocks in `CONTRACT.md`. |
| D22 | The brain is a `Brain` protocol (`async handle(ctx: RunContext)`) injected into `RunManager`; `RunContext` is the only way a brain emits events or touches actions/approvals. Until P2 the core runs `UnavailableBrain`, so runs fail with `unavailable` and `/health` says `degraded`. | The §5 ordering and exactly-once `run.finished` are enforced in one place, whatever the brain does. The contract suite drives the real core with a scripted test brain, with no LLM. |
| D23 | `run.started` is published synchronously in `submit()`, before the run task exists. In P1 the route is the `mode` override or `agent`; P2 runs the fast path/router before `submit` publishes. | Nothing can be emitted for a run before its `run.started`. |
| D24 | Before `assistant.done` (normal or interrupted), the run is *settled*: its running actions are cancelled and its pending approvals expire. | Keeps `assistant.done` the last run-body event (§5), even if a brain replies while a tool is still running. |
| D25 | Approval channel rules live in `tools/approvals.py` (`can_approve`): `dangerous` can be approved only from `app`; `write` from `app`, `voice` or `telegram`. Any channel may deny. A violation is `permission` (403). REST decisions count as `app`; voice and Telegram resolve in-process. | Contract §3 tier rules are enforced in the approvals layer, not left to clients. |
| D26 | On startup the core cancels runs/actions left `running` and expires every pending approval (an approval can't outlive the run waiting on it). | A crash never leaves the app showing work that can't finish. |
| D27 | `/kill` runs voice stop, approval expiry and run cancellation concurrently, waits ≤ 350 ms for the cancelled runs to emit `run.finished`, and reports counts. Measured under 50 ms in tests (limit 500 ms). | Kickoff §3 kill-switch budget. |
| D28 | `scripts/check_contract.py` generates `openapi.yaml` from the **real core**. It also fails if the mock's normalized OpenAPI differs from the core's. | P1: the core is the source of truth, and the mock must never drift from it. |
| D29 | **Supersedes D23.** The route is decided inside the run task, by an optional `Brain.route()`, and `run.started` is published right after it. `POST …/messages` still returns 202 immediately. If a run is cancelled while routing, `run.started` is published before `run.finished`. | `run.started.route` must be the real route. The router model can take up to 1.5 s, which must not block the HTTP response. |
| D30 | LiteLLM is forced offline (`LITELLM_OFFLINE_MODE=true`, local cost map) with message logging off. A test asserts that only loopback hosts are contacted. | Kickoff §1: no telemetry, and nothing leaves the PC by default. |
| D31 | Tools are exposed to the model as `server__tool` (dots are not valid function names for every provider), mapped back before validation. | Portable function calling. |
| D32 | `chitchat` has no contract `Route`, so it's reported as `agent`; it just gets no tools. A forced `fast` with no matching intent gives a plain reply on route `fast`. | The contract enum is `fast | agent | cloud`. |
| D33 | Graph shape: `prepare` (side effects: audited action + approval rows, exactly once) → `approve` (`interrupt`) → `execute`. Checkpoints live in `SANTRO_HOME/checkpoints.db` (separate from `santro.db`) and each run's thread is deleted when it ends. | LangGraph re-runs only the interrupted node on resume, so approvals are never duplicated. A separate file avoids lock contention. |
| D34 | Interim taint rule until P4's trust layer: once any tool with `untrusted_output` has returned in a run, every later tool call in that run is `untrusted_origin=true` (so at least `write`, so approval). Untrusted output reaches the model wrapped in `<untrusted source="…">`. | Conservative. P4 narrows it to calls whose arguments actually derive from tainted content. |
| D35 | The fast-path tool names (`FAST_PATH_TOOLS`, also in `AGENTS.md`) are what Codex's `apps`, `media` and `notes` servers must expose. A missing tool gives an honest reply ("… the media tools aren't installed yet"), never a fake success. | The fast path stays LLM-free and truthful before C5 lands. |
| D36 | The context budget is 8192 / 6144 / 3072 prompt tokens (turbo / balanced / lite), estimated at about 4 characters per token. Oldest history goes first, then memories (max 6); the persona and the current message always stay. | Small local models degrade with long prompts; no tokenizer dependency. |
| D37 | `/health` is `ok` only when the brain is wired **and** Ollama answers `/api/ps` (cached 10 s, 0.5 s timeout); `models_loaded` comes from the same call. Environment: `SANTRO_LLM_PROVIDER=ollama|fake`, `SANTRO_OLLAMA_URL` (default `http://127.0.0.1:11434`). | The app can show a "start Ollama" hint, and `/health` stays fast. |
| D38 | Titles are generated by the router model (or main on lite) with a 6 s timeout. Fast-path runs use a heuristic title, so the fast path never touches an LLM. The title is applied only if the session is still "New chat". | Cheap, and never overrides a user rename. |
| D39 | The temporary `echo.say` dev tool (read tier) is registered so the agent loop has a tool before P4/P5. It is removed in P5. | Kickoff P2. |
| D40 | LiteLLM uses its **httpx** transport (`disable_aiohttp_transport`), and every Ollama call first checks the cached probe (0.5 s timeout) and fails fast with `unavailable`. Our own Ollama clients ignore proxy environment variables. | Found in CI: aiohttp's transport couldn't reach Ollama on Windows' Proactor loop, and refused connections take about 2 s per attempt there. Ollama is always local, so a corporate proxy must never sit in front of it. |
| D41 | Semantic memory stores only **semantic facts** and **ingested chunks**. Profile facts are always injected in full (they are few and always relevant), so they aren't vectorised. | Small prompts, exact profile recall. |
| D42 | One LanceDB table per embedding model. A new table is filled from the SQLite facts on start; ingested files re-index on the next scan (their hashes are per file, not per model). | Vectors from different models are never compared. Switching profile is safe. |
| D43 | Recall threshold per embedder: 0.35 for real models, 0.15 for the hashing embedder. The writer dedupes at cosine > 0.9 and indexes each new fact immediately, so duplicates within one extraction batch also merge. | Thresholds depend on the embedding space; immediate indexing closes the dedupe race. |
| D44 | The memory writer runs only after successful, non-fast, non-system runs whose user text has a first-person cue. The text is secret-redacted **before** it reaches the LLM, and every candidate is filtered again (key patterns, JWTs, private keys, long hex/base64, `password is …`, Luhn-valid card numbers). | No LLM call on every command, and secrets never reach a model or the database. |
| D45 | Episodic memory is SQLite FTS5 (`porter unicode61`), not vectors. The FTS table is created by raw SQL in migration 0002 and hidden from Alembic autogenerate (`include_object`). | Cheap, exact keyword recall of past exchanges, with no extra embedding cost. |
| D46 | Working memory keeps the last 12 messages verbatim. Once 6 or more older messages haven't been summarised, a background job folds them into a ≤ 120-word summary stored in `kv_state`. Deleting a session drops its episodes and summary. | Prompt assembly never waits on an LLM. |
| D47 | Ingest skips hidden folders, `node_modules`, virtualenvs and build directories, and files over 10 MB. Chunks are prefixed with the file name, and vanished files or files outside the configured folders are removed on each scan. A settings change restarts the watcher and rescans. | Keeps the index relevant and bounded. |
| D48 | **No tokenizer downloads.** tiktoken's `read_file` is hooked before LiteLLM loads: `cl100k_base` is served from a copy shipped in `santro/brain/tokenizers` (verified by SHA-256), and every other tokenizer URL is refused. | Windows CI showed LiteLLM fetching `cl100k_base` from `openaipublic.blob.core.windows.net` on every Ollama call (its Windows wheel doesn't bundle the file). That breaks the "nothing leaves the PC" rule. |
| D49 | Loopback always bypasses proxies. Registry/system proxies are copied into `HTTP(S)_PROXY` (so cloud calls keep working) and `localhost,127.0.0.1,::1` are added to `NO_PROXY`. | httpx (used by LiteLLM) honours system proxies, and a corporate proxy must never sit between Santro and the local Ollama. |
| D50 | The LiteLLM warm-up thread also pre-imports the Ollama provider, the HTTP handler and the tokenizer (about 4–7 s, off the event loop at startup). | Otherwise the user's first message pays for it, and on slow Windows machines the router misses its 1.5 s budget (it then falls back to agent, which is correct but slower). |
| D51 | Tool metadata (tier, `untrusted_output`, `timeout_s`) travels in MCP `_meta.santro`. A tool without it is treated as `dangerous`. | One source of truth (the server's decorator); fail closed for unknown servers. |
| D52 | `ToolError` crosses MCP as `[code] message` inside the error text; any other server exception surfaces as `internal` without its text (mcp hides crash details). | Contract §6 codes survive the protocol, and stack traces never reach the model. |
| D53 | **Supersedes D34.** Taint is tracked per run (`TaintTracker`, kept in graph state). After untrusted output, a call is `untrusted_origin` if its arguments derive from that text (substring of 4+ characters, or 60%+ shared words over 3+ words), **or** if it has side effects (`write`/`dangerous`). Untrusted-origin calls are at least `write`, and their approvals are **app-only** (`voice_allowed=false`; voice and Telegram are refused). | Satisfies contract §3 without approval fatigue: "search the web, then read my notes" stays smooth, while anything an injected page could steer needs a deliberate tap in the app. |
| D54 | The registry starts servers in the background (the core doesn't wait). A failed call that hits a broken connection tears it down immediately; 30 s pings catch silent deaths. | Fast startup; crash recovery without waiting for the next health tick. |
| D55 | The tool types and execution policy moved from `brain/tools.py` to `tools/` (`types`, `local`, `gateway`). The brain only knows `ToolGateway`. | Layering: the gateway owns policy (kickoff §3 step 5); the brain only decides what to call. |
| D56 | `fs` resolves every path fully (`expanduser`, symlinks, `..`) and then requires it to equal or sit under a resolved allowed root. Relative paths are relative to the **first** root. Roots that don't exist are skipped, not created. A root itself can't be moved or deleted. | Containment is checked on the real target, so neither traversal nor a symlink planted inside a root can escape it. |
| D57 | `fs.delete` never unlinks: it moves the item to `SANTRO_HOME/trash/<UTC stamp>_<name>`. Emptying the trash is a user action outside Santro's tools. | A dangerous action that the user approved by mistake is still recoverable. |
| D58 | `shell.run` takes an argv list whose first item must be a **bare** name from the allow-list (no paths; on Windows `.exe/.cmd/.bat/.com` and case are ignored). It runs with no shell, stdin closed, in its own session/process group; on timeout or cancellation the whole tree is killed (`killpg`, or `taskkill /T` on Windows). Output is untrusted. | Metacharacters stay literal, a path can't smuggle in another binary, and a runaway grandchild can't outlive the action. |
| D59 | The browser is headless by default (`SANTRO_BROWSER_HEADED=1` shows it). `SANTRO_BROWSER_EXECUTABLE` uses an installed Chrome instead of Playwright's download. Search defaults to DuckDuckGo's HTML endpoint (`SANTRO_SEARCH_URL` overrides it). `open` accepts http(s) only. `click`/`fill` are `safe` (no data leaves the page); `submit` is `write`. | Kickoff P5 tiers. No API key is needed for search, and the user can point it at a self-hosted engine. |
| D60 | `click` and `submit` watch for a main-frame navigation for 0.5 s; if one starts, they wait for the new page to load before returning. | Returns the page the action led to, without a fixed sleep and without slowing in-page buttons. |
| D61 | `SANTRO_TOOL_SERVERS` selects which discovered servers start (comma-separated; unset = all, empty = none). The test suite sets it to empty, and tests that need the built-ins opt back in. The SDK decorator takes `name=` so a Python function can expose a tool whose name is a builtin (`fs.list`). | Each core in a test would otherwise spawn three server processes. |
| D62 | Secrets live in `santro.config.secrets` (service `santro`; entries `github_token`, `google_oauth`, `gemini_api_key`). Reads never raise (a missing backend just means "not connected"); writes raise `SecretsUnavailableError` with an actionable hint. | One place that touches the keyring; servers and the brain share it. |
| D63 | External API clients live in `santro/tools/integrations/` and raise `ToolError`. Tool servers are thin wrappers; the P9 watchers (`github_ci`, `email_vip`, `calendar`) will reuse the same clients. | One implementation of auth, paging and error mapping per service. |
| D64 | **Google uses plain REST over httpx plus our own installed-app flow** (authorization code + PKCE, loopback redirect on `127.0.0.1`, RFC 8252), instead of `google-api-python-client`/`google-auth-oauthlib` from the kickoff stack table. Scopes: `gmail.readonly`, `gmail.compose`, `calendar.events`. Only the refresh token and the client id/secret are stored; access tokens stay in memory and are refreshed once on a 401. | The Google libraries are synchronous (they would block the event loop), pull in `requests` and discovery documents, and can't be mocked with respx, which the P6 acceptance criteria require. The flow is the same one `InstalledAppFlow` runs. |
| D65 | One `google` server with verb names: `search_email`, `read_email`, `draft_email`, `send_email`, `list_events`, `create_event`. | Contract §6: `snake_case` verbs, server name = prefix; `google.search` alone would be ambiguous. |
| D66 | `untrusted_output` is set wherever other people write the text: `github.issues`, `github.pulls`, `github.ci_logs`, `google.search_email`, `google.read_email`, `google.list_events`. `github.repos` and `github.ci_status` return no free text from others (commit titles are deliberately omitted). | Contract §6 rule for external content; the kickoff named only the most obvious ones. Emails and invites are classic injection carriers. |
| D67 | `ci_logs` fetches the log redirect **without** the token (short-lived storage URL), streams it keeping only the tail, strips timestamps and ANSI colours, and covers at most 3 failed jobs. | Never leak the PAT to a third host; bounded memory and prompt size. |
| D68 | `draft_email` is `safe` (it stays in Drafts); `send_email` and `create_event` are `write`. Event times without an offset use `[user] timezone`; a date alone makes an all-day event; the default length is 1 hour; invitations go out (`sendUpdates=all`) only when attendees are given. | Matches what a person means by "tomorrow at 3", and nobody is contacted without an approved action. |
| D69 | `santro auth github|google|status|logout` validates every credential with a read-only call before storing it, never echoes it, and `logout google` also revokes the grant. `SANTRO_GITHUB_API_URL` supports GitHub Enterprise. | A typo'd token fails at setup, not in the middle of a conversation. |
| D70 | Silero VAD and openWakeWord run on **onnxruntime directly** (our own ~150-line port of openWakeWord's streaming features), not the `silero-vad`/`openwakeword` packages. Scores match the reference library on the fixtures (0.986 vs 0.986; noise 0.31 vs 0.28). | The packages pull in torch (~2 GB) or tflite-runtime (no wheels for Python 3.12 on Linux) plus scikit-learn; onnxruntime is already needed by Kokoro/Piper. |
| D71 | The Silero VAD model (MIT, 2 MB) is vendored in `core/voice/models/`; everything else is downloaded once by `python -m voice setup` into `SANTRO_HOME/models/voice`. The running process never downloads (`local_files_only`). | VAD tests run anywhere, and the privacy rule holds at runtime. openWakeWord's models are CC BY-NC-SA, so they are not committed. |
| D72 | WAV fixtures are **synthesized** (ffmpeg's flite voices: "hey jarvis", a weather question, a pangram, pink noise), not recorded. Real-voice checks are the manual test in `docs/VOICE.md`. | No microphone recordings were available while building; synthetic speech still exercises VAD, wake word, STT and barge-in timing deterministically. |
| D73 | IPC: the voice process binds PUB + REP on random `127.0.0.1` ports and prints a one-line JSON handshake; every command carries a per-launch token (`SANTRO_VOICE_TOKEN`, compared in constant time); stdin EOF means the core died, so the process exits. | No port conflicts, no other local process can command it, and no orphan keeps the mic open. |
| D74 | Contract **1.1.0** (REQ-001): `voice.input_device` / `output_device` and `GET /voice/devices`. Device ids are `"<name>, <host API>"`, which sounddevice accepts directly. | Kickoff P7 asks for device selection in settings; the app needs the list. Names are stable across reboots, unlike indices. |
| D75 | A final utterance becomes a user message in a session titled **Voice** (channel `voice`) and a run; `stt.final` carries that message id. The run's `assistant.token`s are split into sentences in the core and sent to TTS one by one; Markdown is stripped and code blocks are replaced by "I've put the code in the app." | Speech starts after the first sentence instead of the whole reply; voice history is ordinary chat history. |
| D76 | Voice approvals: while a voice-allowed approval from a voice run is pending, a short "yes"/"no" utterance decides it (channel `voice`); anything longer is a new request. For approvals that aren't voice-allowed, Santro says to use the app. | The gateway still enforces the tier rules (dangerous / untrusted are app-only); the bridge only routes the answer. |
| D77 | Barge-in: VAD ≥ 0.85 for 96 ms, ignored for the first 300 ms of playback; playback stops within one 20 ms block. Measured on the fixtures: 50–109 ms after speech onset, plus 20 ms to silence. | Meets the < 150 ms target while resisting the speaker's own echo. |
| D78 | `voice_latency_ms` = VAD end-of-speech → first reply audio, logged per turn in `logs/voice.jsonl` (and the core log) with `stt_ms`, `core_ms`, `tts_ms`; `python -m voice latency` summarises p50/p90. The next sentence is synthesized while the current one plays. | The kickoff's ~1 s turbo target needs measurement on the real PC; the breakdown shows where time goes. |
| D79 | The `voice` extra includes GPL-3.0 components (espeak-ng via espeakng-loader, phonemizer, piper-tts). Santro's own code stays MIT. | Every usable local TTS here phonemizes with espeak-ng; personal use is unaffected, redistribution must follow the GPL (noted in `docs/VOICE.md`). |
| D80 | `python -m voice --fake` swaps in deterministic engines (WAV replay, scripted transcripts, tone TTS, timed player, frame-count wake word); the end-to-end tests run a real core against a real voice process this way. `SANTRO_VOICE_AUTOSTART=0` keeps test cores from spawning voice. | Tests the real process, IPC, supervision and approvals on every OS in CI without audio hardware or large models. |
| D81 | CI installs the voice extra and downloads `tiny.en` + the wake-word models with `python -m voice setup` (so the downloader is exercised too); `SANTRO_REQUIRE_VOICE_MODELS=1` turns model-test skips into failures there. | Locally (or offline) model tests skip with a clear reason; CI must actually run them. |
| D82 | Before spawning the voice process the core checks the model files on disk (no faster-whisper import) and answers 503 at once if any are missing; "models missing" is re-checked on every start, so running `setup` needs no restart. Every failed launch kills the process and closes ZeroMQ with `destroy(linger=0)`. | Found on Windows CI: importing faster-whisper just to check took long enough to time out the request, and a context left open then hung at garbage collection. |
| D83 | The core never ties the voice link to its event loop: it starts the process with plain `subprocess.Popen` (driven from worker threads) and talks ZeroMQ with plain sockets in threads (a single-thread executor for REQ, a daemon reader thread for SUB), closed explicitly with `destroy(linger=0)`. The voice process runs its own selector loop for `zmq.asyncio` and watches stdin from a daemon thread; the Whisper model is freed explicitly on shutdown. | Found on Windows CI: `zmq.asyncio` needs tornado on the Proactor loop, asyncio can't spawn subprocesses on a selector loop, a context left to garbage collection hangs, and CTranslate2's OpenMP threads deadlock interpreter exit. Threads work the same on every OS and loop. |
| D84 | Finishing actions is serialised by one lock in `ActionLog`, held from the lookup through the update to publishing `tool.finished` (`cancel_running` holds it across all its actions). So an action finishes exactly once, and when a run's cleanup returns, every `tool.finished` is already out, even when the kill switch is cancelling the same actions. | Found on CI: both paths read "running" in separate DB sessions, so `tool.finished` was emitted twice or after `run.finished`, breaking the §5 ordering guarantee. |
| D85 | The wake-word classifier is a small MLP (1536 → 128 → 128 → 1) trained **in numpy** and exported with the `onnx` package (`wakeword` extra), instead of openWakeWord's torch training stack. Features come from the same `FeaturePipeline` class the live detector uses. | No torch/tensorflow (gigabytes) for a model with ~200k weights; training takes minutes on a CPU, and train/serve features cannot drift apart. |
| D86 | Training data is synthesized with Piper's multi-speaker voices (LibriTTS-R, VCTK, L2-ARCTIC with Indian and other accents, plus UK/US singles) at random speeds and noise settings. Negatives: near misses, cut-off positives ("hey san…"), sentences, conversation crops, noise. All of it is augmented in numpy (gain, synthetic room reverb, noise at 3–25 dB SNR, end-aligned placement). | openWakeWord's recipe, adapted to tools already in the voice extra; the user's own recordings and real background audio plug in through `--positives-dir` / `--negatives-dir`. |
| D87 | Every model is evaluated **streamed through the live detector** (recall on held-out phrases, false wakes per hour on `--eval-minutes` of audio), after one round of hard-negative mining on fresh conversation. It is installed only if recall ≥ 0.7 and false wakes ≤ 1/hour; the previous model is kept as `.previous.onnx`. | Clip-level validation hides the errors that matter: on the small fixture-based test set, a model with 0% clip-level false accepts still woke ~500 times per hour on continuous speech; conversation crops and mining brought that to ~120–150 (toy data with only two source recordings; real numbers come from the full run). |
| D88 | CI runs `train_hey_santro.py --smoke` on Ubuntu with one real Piper voice (download, synthesis, features, training, mining, export, streaming test) and checks that the live detector loads the result. The unit tests replace Piper with a synthesizer that replays the WAV fixtures. | The kickoff's P8 "done when"; the full run (≈40 min) and its quality check belong on the user's PC. |
| D89 | APScheduler 3.11 with a SQLite job store; every job calls `santro.proactive.scheduler.dispatch(store_key, job_id)`, which looks the engine up in a small module registry keyed by the store path. On restart, unchanged jobs are kept (not replaced) so a brief missed while asleep still fires (grace 3 h); watcher misses coalesce (grace 2 min). | APScheduler persists a job's callable by import path, so it can't hold a bound method; the registry is the documented exception to "no singletons". |
| D90 | Routing: high → app + voice (even in quiet hours) + Telegram; normal → app, spoken only for briefs (not in quiet hours, ≤ 1 spoken per 10 min, high speech counts toward it), Telegram only when away and not in quiet hours; low → app. "Away" = no app WebSocket connected. Telegram delivery is the bot's job: it sends notifications whose `delivered_via` includes `telegram`. | Kickoff P9 rules, made concrete; the core stays out of the Telegram API (Codex owns the bot). |
| D91 | Briefs run as ordinary runs in the "Briefs" session (`BriefBrain`): the reply is the brief text; the `brief` notification carries the same text and a separate speakable version. Missing sections (Codex's are not written yet) and failing ones are skipped; with none, the brief is a greeting and "Nothing new to report." | `/briefs/{kind}/run` keeps the contract's `202 {run_id}` and the run ordering guarantee; a scheduled brief and a requested one are the same thing. |
| D92 | Watchers record a baseline on their first run and only notify about items that appear afterwards; per-item `dedupe_key`s make repeats harmless. CI failures on main/master/trunk/develop are high priority, others normal. VIP email notifications carry sender, subject and a 140-char snippet, never the body. | Enabling a watcher must not flood the user; privacy rules forbid logging or relaying full email bodies. |
| D93 | Plug-ins get `ctx.call_tool` for **read-tier** tools only (checked against the gateway's tier before invoking) and a per-plug-in key-value namespace (`plugin:<name>` in `kv_state`). | Watchers run unattended: nothing they do may need an approval. |
| D94 | `SANTRO_PROACTIVE=0` disables the scheduler (tests set it); freezegun tests run the core's lifespan in the test's event loop with `real_asyncio=True`, so APScheduler's timers keep working while wall-clock time is frozen. | Deterministic scheduling tests with the real scheduler and job store. |
| D95 | Evals run in-process with the real brain, gateway and approvals, but **simulated tools** built from the servers' own `ToolDefinition`s (imported, never run) plus stand-ins for Codex's fast-path tools until those servers exist. Every approval is approved; the highest tier requested is graded. | Measures exactly what the model and policy decide without touching the PC; stays correct as servers change, since specs come from the code. |
| D96 | Contract **1.2.0** (REQ-002): eval cases may carry `fixtures` (simulated tool results), and §8 states the grading rules: ordered subsequence for `tools`, subset args (case-insensitive strings), highest approval tier, `chitchat` reports `agent`. | Injection cases need attacker-controlled tool output; case authors (Codex) and the runner must agree on grading. |
| D97 | `--fake` evals use an oracle model that replays each case's expectation (filling required args the case leaves open with placeholders). CI runs it on every push once golden cases exist. | Without Ollama in CI, this still catches broken cases and regressions in the fast path, router plumbing, tiers, taint escalation and approvals. |
| D98 | Startup backups use SQLite's online backup API before migrations and keep 5; a failed backup logs a warning and never blocks startup. `santro doctor` tells you how to restore one. | A bad migration or corruption is recoverable without making startup fragile. |
| D99 | `santro doctor` lists audio devices in a child process (`python -m voice devices`) and probes the keyring with a throwaway entry; checks run concurrently, each capped at 30 s, and a crashing check is reported as a failure, not raised. | A broken audio driver or keyring daemon must not hang or crash the self-check. |
| D100 | Hardening fix: the voice restart budget was refilled by every successful restart, so a process that crashed soon after starting was restarted forever. Now only a manual start, or a crash after 2 minutes of stable running, refills it. | Supervision must give up on a crash loop and say so (`voice.status.reason`). |
| D101 | Tests that touch a live core's objects directly (submit a run, decide an approval) do it on the core's own loop via `LiveServer.in_core`, never from the test's loop. | The harness runs uvicorn in a thread; cancelling a task or sharing an `asyncio.Lock` across loops is a race. It made `test_kill_is_fast_and_total` flaky on Windows (`run.finished` before `tool.finished`); the core's ordering was never at fault. |
| D102 | Contract **1.2.1** (REQ-003): Claude Code owns a seed eval suite, `core/evals/seed/*.yaml` (68 cases, all 13 categories), which runs with Codex's `golden/`. Its first `--fake` run found a fast-path misfire ("open up chrome" → app `upchrome`) and five phrasings that fell through to the agent ("put the volume at 40", "turn the volume up a bit", "go back to the previous track", "what day is it today", "remind me to call mom"); all are fixed and pinned in `test_fastpath.py`. "Remind me to …" is a todo only when it carries no time ("at 5", "tomorrow"): those need scheduling, so they go to the agent. The oracle's placeholder args now honour `minLength`/`minItems`. | P10 can't wait for Codex's cases, and `golden/` is Codex's lane. Fake-mode results on the seed suite measure everything except the model; the model's share is measured on the user's PC. |
| D103 | `SANTRO_FAKE_SCRIPT` lets a real core process run a scripted model. Rules match a substring of the user's message, make tool calls only when tools are on offer and no tool result has arrived yet, then reply. Anything unmatched falls back to the plain fake model's echo. | The end-to-end smoke test and the app's e2e tests need a real core process with predictable answers, without Ollama. The fake provider already existed for demos; scripts make it useful. |
| D104 | `e2e_smoke.py` waits until `/tools` lists `fs.write` and `shell.run` before its scenarios, and stops the core with Ctrl+C / Ctrl+Break (falling back to a kill after 30 s). | Tool servers start in the background, so a message sent too early sees no tools (seen as a flaky local run). Stopping with a signal exercises the bounded shutdown on every CI run. |
| D105 | The app was checked against the real core from a scratch copy; the reusable pieces live in `docs/integration/` for Codex to adopt. Claude Code never edits `app/`. | Stay in lane (kickoff §1.9) while still verifying the real integration, not just the mock. |
| D106 | Every command that prints status symbols (`santro`, `santro doctor`, `run_evals.py`, `e2e_smoke.py`) switches stdout/stderr to UTF-8 first (`santro.observability.console.utf8_stdio`). | Found in CI: on Windows, piped output defaults to cp1252, and printing "✓" crashed the smoke test. The same would hit `santro doctor > report.txt` on a user's PC. |
| D107 | App-track handover: Claude Code owns both tracks (contract **1.2.2**). Codex's branch (C1–C4, onboarding, setup scripts, benchmark, 86 golden cases) is merged as-is. Its two requests were renumbered REQ-004/005 and accepted: the `app` CI job, and required event-envelope fields, so the app's generator no longer patches the schema. `docs/KICKOFF_APP.md` keeps the plan but points to `contracts/CONTRACT.md` instead of repeating Part A. Work stays on this session's branch rather than `claude/C<n>-<slug>`, the one branch this session may push to. | One canonical contract, and one place for the history. |
| D108 | Until C5's servers exist and C10 fixes the golden cases' tool names (e.g. `google.gmail_search` → `google.search_email`, `shell.run {command}` → `{argv}`, no `memory.*` tools), CI's eval step runs only the seed suite; the golden cases join it in C10. | Codex wrote the golden cases against tool names that didn't exist yet; failing CI on them now would block unrelated work. |
| D109 | C3 builds the Settings form from the contract. `pnpm gen:types` also emits `src/api/settings-schema.ts`, the Settings schema with `$ref`s inlined. `fields.ts` derives each control (boolean, number with bounds, nullable, enum, enum-list, time, list, ordered list, device) and a zod validator from it, and react-hook-form runs the form. The only hand-written parts are labels, help text and three hints: time keys, the ordered `briefs.sections`, and voice devices from `GET /voice/devices`. Server 422 `loc` paths map back onto fields. | A new or changed Settings field shows up correctly, validated, without UI work, and can't drift from the contract. It also fixed a real bug: nullable numbers (`telegram.allowed_chat_id`, `user.latitude`) were saved as strings, so saving those sections failed. |
| D110 | App UX conventions from C3: a confirmation dialog (Radix) instead of `window.confirm`/`prompt`, which Tauri webviews may block; optimistic toggles that roll back if the core refuses; a manual access token kept in memory only (never `localStorage`), so it doesn't survive a reload by design. | Works inside Tauri; the UI feels instant; the token is never written to disk by the app. |
| D111 | App REST calls send the token the connection resolved: the manual override, or the one Tauri reads from `SANTRO_HOME/auth_token`. It's kept in a module variable (`coreToken()`), not React state or storage, and every page uses `useCoreClient()`. | Bug found in C4: pages built their client from the manual override only, so in the real Tauri app (no override) every REST call went out unauthenticated and got a 401. Browser tests never caught it because they always signed in manually. |
| D112 | Approvals live in one store (`stores/approvals.ts`), fed by `approval.requested`/`approval.resolved` and re-seeded from `GET /approvals?status=pending` on every (re)connect, since v1 has no event replay. The rail badge, the global modal (oldest first, "Review later") and the Approvals page all read it. Lists that both load over REST and follow events (Memory, Activity, approvals) replay events that arrive during a load on top of its result. | Found by a flaky e2e test: a slow first load overwrote a fact added a moment later. The same race existed in Activity and the approvals re-seed. |
| D113 | Contract **1.2.3** (docs, §11): the mock's approval scenario can produce `google.send_email` (`email`) and `untrusted_origin` (`untrusted`) approvals. Expiry is tested with a separate mock process (`--approval-ttl 4`). | C4's done-when needs the email preview and the outside-content warning tested against the mock. |
| D114 | C5 tool names follow the app brief: `media.play_pause`, `media.volume_set {level}`, `media.mute {on}`, `notes.todo_add`, `notes.todo_list`. The fast path, the seed evals and the mock moved to them; the eval stand-ins are gone now that the real servers exist. "pause" and "play" both map to `play_pause`, a toggle. Extras the fast path already used stay: `media.volume_change`, `apps.show_desktop`. | One name per action everywhere. No OS exposes a reliable "is it playing" for every player, so a toggle is what all three platforms can really do. |
| D115 | `media`/`apps` call a per-OS adapter (`servers/_os/`: Linux playerctl/wpctl/pactl/wmctrl, macOS `osascript`, Windows Win32 + pycaw) through an injectable `Runner`. Tests check the exact commands with a fake runner; CI also runs `mypy --platform win32` on the servers. | The Windows code type-checks on Linux CI, and nothing runs on the CI machine. |
| D116 | `apps.close` is **write**: it asks the app to quit (`taskkill` without `/F`, AppleScript `quit`, SIGTERM) and never force-kills. App names resolve through `apps_aliases.toml`, merged per key with `~/.santro/apps_aliases.toml`; unknown names are tried as given. | Closing can lose unsaved work, so it gets an approval; a graceful quit lets the app prompt to save. |
| D117 | `web.fetch` refuses the local network: only http(s), no `localhost`/`.local`/`.internal`, and every resolved address (IPv4-mapped included) must be global, checked again on each redirect hop (max 5), 3 MB, text types only, no proxy env. `apps.open_url` and `web.fetch` reject other schemes (`javascript:`, `data:`, `file:`) instead of prefixing `https://`. | A page or a prompt-injected instruction must not turn Santro into a probe of your router or the cloud metadata address. |
| D118 | Setup scripts never stop on an optional step: Chromium, the benchmark and model pulls are reported in a final summary (✓/!/-/✗, exit 1 if anything failed), and only uv or `uv sync` failing aborts. They check Ollama is *running*, not just installed, pull models from `benchmark.py --models` (santro.toml's `profile`/`[models]`, then benchmark.json, then lite, the core's own order), install the core's Python Playwright Chromium, and list only the Linux packages that are missing. `--voice/--no-voice` skip the prompt. `--dry-run` changes nothing (no `uv run` that could create a venv). `setup.ps1` is ASCII and Windows PowerShell 5.1-compatible; CI dry-runs it under 5.1 and 7, and `setup.sh` (bash 3.2-safe for macOS) on Linux and macOS. | One model table instead of two hand-copied ones; a half-finished setup should say exactly what's left rather than stop at the first network hiccup. |
| D119 | Contract **1.3.0**: `openapi.yaml` carries §9's `Benchmark` schema, so the app's benchmark type is generated. | Contract types come only from `pnpm gen:types`. |
| D120 | Onboarding is a four-step wizard (Your PC → About you → Voice → Done). It prefills from `GET /settings` instead of a hard-coded name, offers "Use <recommended>" when the active profile differs from benchmark.json's, validates the time zone against the browser's IANA list, and its mic test passes only if a `voice.level` ≥ 0.05 arrived while push-to-talk was held. The wake test passes when the Core starts listening without the button held (30 s). Release waits for the press's request, so a quick tap can't race it, and network errors are reported. "Run setup again" in Settings reopens it. e2e simulates the Tauri shell (`__TAURI_INTERNALS__`) to feed benchmark.json. | The first-run screen should prove the pieces work, not only display them. |
| D121 | Contract **1.4.0** (supersedes D25's "REST decisions count as `app`"): `POST /approvals/{id}` takes `channel` (`app`/`telegram`/`cli`, default `app`). The core and the mock refuse approving `dangerous` or untrusted-origin approvals from `telegram`/`cli` (403); `write` may be approved from the CLI too. Voice still decides in-process. | The brief makes the bot and the CLI REST clients, so the core must know who decided. The channel is the client's declaration, not authentication (every client holds the same token); it stops honest clients from approving what only the app may, and the clients check first to explain why. |
| D122 | The CLI and the bot share `santro.interfaces.client` (async httpx + websockets; models from `santro.api.schemas`; unknown events skipped; `SANTRO_CORE_URL` must be loopback) and `runs.follow` (a run's events as a few updates, ending at `run.finished`). A test fails the build if `santro/interfaces` imports anything but the schemas, config and itself. | One client to keep correct; the "API client only" rule is checked, not just stated. |
| D123 | `santro` is one Typer app: `interfaces/cli.py` builds it, `__main__.register_core_commands` adds `serve` (also the default with no command), `init`, `paths`, `doctor`, `auth github|google|telegram|status|logout`. `main(argv)` returns an exit code (0 ok, 1 failed, 2 usage, 3 core unreachable). `santro chat` reads input in plain Python and runs each turn in its own event loop, so Ctrl+C stops that reply (the run is cancelled) and the prompt survives; approval prompts read on a daemon thread so a stopped turn never waits for Enter. | Predictable Ctrl+C, scriptable exit codes, one entry point. |
| D124 | The Telegram bot is `santro telegram` (long polling, token in the keyring as `telegram_token`), a separate process from the core. It answers only `allowed_chat_id` while `enabled`, live-updated from `settings.updated`; ignored chats are logged with their id (how you find yours). Replies stream into one message edited ≤ 1/s; events that arrive before the bot registers a run are buffered (last 20 runs). Approvals of its own session get buttons (Deny only when app-only). It forwards `notification`s whose `delivered_via` has `telegram`, except the brief it just streamed. Telegram calls sit behind a 3-method `Sender`, so tests drive the bridge against the mock with a fake Telegram and check the PTB wiring on a mocked `Application`. | Telegram is optional and talks to the internet; keeping it out of the core process keeps the core loopback-only, and a crash there can't take the core down. |
| D125 | The desktop shell (Rust) owns only what needs the OS: tray menu and icon, show/hide and the mini window, single instance, window-state, close-to-tray, autostart, and the plugin wiring. Anything that calls the core (push-to-talk, mute, brief, kill) goes through the web UI's API client; the tray asks for it with a `tray-action` event. The tray icon is drawn at runtime (a coloured orb per voice state), so there are no per-state icon files. | One API client and one token holder; the Rust side stays small and testable (`cargo test`, clippy in CI's new `desktop-shell` job). |
| D126 | Hotkeys are Tauri accelerator strings stored with the Tauri store (`desktop.json`; localStorage in a browser), not in the core's settings: they belong to this PC's app. The same string registers the global shortcut and matches in-window keys, and in-window handling is skipped for actions the OS accepted globally. A hold ends when *any* key of the combo is released (people let go of Ctrl first). Shortcuts another app owns are reported in Settings → Desktop. | Configurable without a contract change; the hold-to-talk key can't get stuck on. |
| D127 | Notification delivery: high → native with sound + toast; normal → native only when Santro isn't focused, otherwise a toast; low → the Notifications page only. Native needs the user's opt-in. The desktop notification plugin doesn't report clicks, so a native notification remembers its id and, if Santro is focused within 60 s, opens `/notifications?focus=<id>` (highlighted, marked read). | Matches the core's routing (D90) without double-alerting a user who's looking at the app. |
| D128 | The mini window is a second webview (`#/mini`) with its own read-only connection and a captions store fed by `stt.*`/`assistant.*` (tail only, ~160 chars); a failed run shows "⚠ reason" instead of nothing. Tauri is pinned to the 2.12 line (Rust `~2.12`, JS `~2.12`) because `tauri build` requires matching minors and 2.13 is newer than the repo's pnpm minimum-release-age rule allows. | No duplicated state between windows; the supply-chain rule is kept rather than excepted. |
| D129 | The jobs watcher reads RSS/Atom with `feedparser` (in a thread) and JSON Feed itself; matches any keyword (all postings if none) and any location (any if none; "Remote" also matches WFH/anywhere); dedupes by a SHA-256 of the URL in its state (last 2000) and by `dedupe_key`; caps the first check at 5 and every check at 10; `high` when the title has 2+ keywords. The `jobs` brief section reuses the same matcher with its own "since the last brief" state. | Turning it on shouldn't flood you, and the brief and the notifications never disagree about what matches. |
| D130 | Brief sections only read: read-tier tools through `ctx.call_tool` (wrapped by `safe_call`, which turns any failure into "skip") or a plain GET (Open-Meteo). Each returns `None` when its source isn't configured, so the default section list makes no network request until you set a location, connect an account or add feeds. `speakable` is clamped to 3 sentences. Evening briefs look at tomorrow (weather, calendar, due todos). | Privacy (every call is one you enabled) and a brief that never fails because one source is down. |
| D131 | A `greeting` section, when listed, replaces the runner's built-in opening line (otherwise the greeting is unchanged). `focus` is rule-based: the most urgent todo (overdue → due → first) in the longest free block of 45+ minutes between 09:00 and 18:00. | No double greeting; a useful suggestion without a model call. |
| D132 | **Supersedes D108.** C10 fixed the golden suite instead of excluding it: 37 problems found by the new `run_evals.py --validate` (non-existent tools such as `google.gmail_search` and `memory.*`, `shell.run {command}` instead of `{argv}`, `fs.search {path}`, approvals below the tool's tier, a relative date in `todo_add`). Memory cases expect no tools (memory is automatic). Injection cases now carry the injected text as tool `fixtures`, like the seed suite. CI validates, then runs both suites in fake mode (154/154). | The cases are now checked against the real tool specs on every push, so they can't drift again. |
| D133 | `--validate`'s injection rule is taint-aware: reading the page or email the user asked about is fine; a tool with side effects *after* a tool with `untrusted_output` must be expected to ask (`write`+). | Matches what the gateway enforces (D53), and doesn't flag the user's own `browser.open` before the page is read. |
| D134 | Fast-path fixes from the golden suite: trailing Indian-English particles and courtesy words are stripped ("open vs code da", "thanks pa"); "website/site/page" is never an app; `start` and `switch to`/`bring … to front` (new `focus_app` → `apps.focus`) only fire for known apps ("start a timer" and "switch to dark mode" go to the agent); new `volume_get` and `help`; "make a note titled X about Y" sets the title. Fast-path intents now carry a `formatter` for replies built from a tool's result. | Faster, correct answers for common phrasings, without new false positives. |
| D135 | `E2E_TARGET=real` runs the app's Playwright suite against the real core: the harness starts `e2e_smoke.py --fake --serve` on the test port, reads its generated token, and stops it with SIGINT (so the core stops cleanly). The serve script has a few rules for the app's prompts ("please approve" → `fs.write`, "approve running this shell command" → `shell.run`, "slow" → a delayed reply). Tests assert on what any core must do; mock-only ones (`/mock/*` endpoints, seeded data, the short approval TTL, the voice simulator) call `mockOnly(test, reason)`. CI runs both targets. | The brief's "E2E passes against both"; the skips are explicit, so nothing silently stops being tested. |
| D136 | C11 performance: the orb draws at 20 fps when idle (60 while listening/speaking/thinking) and stops when hidden, measured at 3.5% of one core idle (6.3% before). Long lists use `content-visibility: auto`, the browser's own render virtualisation, instead of a virtual-list library. | Meets the "orb under 5% CPU idle" target without a dependency or changing list semantics (find-in-page and screen readers still see every row). |
| D137 | C11 accessibility: axe-core (WCAG 2.1 A/AA) runs on every page in both themes and on onboarding; serious and critical findings fail CI. It found: the kill button's name didn't contain its visible text ("Stop all"); status chips and read notices were below 4.5:1 in the light theme (colours are now theme tokens `--ok`/`--danger`, and read notices no longer use opacity); the memory list was a labelled `div`. A keyboard-only walkthrough (skip link → palette → chat → approval dialog) is a test too. | Regressions show up in CI instead of in use. |
| D138 | Loading, empty and error states: a shared `SkeletonRows` (a live "Loading …" status, shimmer off under reduced motion) shows on first load of conversations, messages, activity, memory and notifications; empty messages only appear after a load finished; load failures show an alert instead of an empty list (activity, approvals, conversations). | "Nothing here" must mean nothing, not "still loading" or "it failed". |
| D139 | Console logs render exceptions as plain tracebacks (`structlog.dev.plain_traceback`), and tests do the same for cores built without log configuration. Since `rich` became a dependency (C7, for the CLI), structlog's default printed every local of every frame: one unexpected error took ~16 s on the core's event loop (freezing voice, Telegram and the API) and could print secrets held in locals. The JSON log file was never affected. A regression test checks a secret held in a local never reaches the console. | Found when `test_unhandled_error_is_a_json_500` timed out; speed and privacy. |
| D140 | From the first use on Santheesh's PC (Telegram): "what is the current time/date" and similar now hit the fast path (they went to the model); a model-server failure now says Ollama isn't running, how to fix it, and that quick commands still work; Telegram voice notes get a reply explaining that voice works at the PC, instead of silence. | Real use shows phrasings the tests didn't. |
| D141 | A `logging.Filter` on Santro's console and file handlers masks `token=…` (also `access_token`, `api_key`) in every record's message, including other libraries' records: uvicorn logs the WebSocket path with its query string, which carries the token (contract §5). Found on Santheesh's PC, where one start logged it in full. structlog's key-based redaction never saw it because the token was inside a plain message string. | The token is the only credential for the API; logs are shared when asking for help. |
| D142 | `santro init` writes this PC's IANA time zone (`tzlocal`, which maps Windows zone names) instead of `UTC`; unknown or unmappable zones fall back to UTC. Bare "what time" / "time now" are fast-path time questions. Found on Santheesh's PC: "what time is it" answered in UTC (5½ h off). Existing `santro.toml` files keep their value (edit `[user] timezone`, or set it in onboarding). | Times, briefs and quiet hours are only right in your own zone. |
| D143 | Push-to-talk keeps every frame from the press (plus the 320 ms pre-roll) instead of starting at the VAD's first speech frame; the wake-word path stays VAD-gated. New `python -m voice mic`: records 3 s through the same capture code and reports silence (zeros: Windows microphone privacy or a muted mic), too quiet (peak below −45 dBFS), no speech, or speech. Found on Santheesh's PC: a held PTT produced `voice.empty_utterance audio_ms=320` (only the pre-roll) and the wake word never fired, i.e. the VAD heard no speech at all. | Holding the key is already the "I'm talking" signal; and "voice doesn't work" needs a one-command answer about the microphone. |
| D144 | The fast path ignores a leading wake word: "hey/hi/ok" + "santro" or "jarvis" (also a clipped "…arvis"/"vis" followed by a comma or space), because the pre-roll often carries the end of the wake phrase into the transcript. Found on Santheesh's PC: "hey jarvis, what time is it" woke Santro but was transcribed with "Jarvis" and went to the (not yet installed) model. | The stand-in wake word mustn't turn quick commands into model questions. |
| D145 | Contract **1.5.0**: the core and the mock answer only a loopback `Host` (`127.0.0.1`, `localhost`, `[::1]`, any port), checked in the outermost ASGI layer before CORS and auth, for HTTP and WebSocket alike (`403 permission`; a refused upgrade is HTTP 403). Every HTTP response, errors included, carries `nosniff`, `no-store`, `X-Frame-Options: DENY` and `no-referrer`. | DNS rebinding lets a web page reach `127.0.0.1` from its own origin; the token already stops it, but `/health` is public and this is defence in depth that no client notices. |
| D146 | After a tool returns outside content (`untrusted_output`), the memory writer learns from the user's message only, not from Santro's reply. The Tool Gateway sets `RunContext.untrusted_seen`, so fast-path and agent runs are both covered. | A page or email that says "remember that …" could otherwise become a fact, and facts go into every later prompt: a prompt injection that outlives its run. |
| D147 | Rejected tokens are logged (`auth.rejected`: path, method, whether a token was sent; never its value). `santro doctor` gains a `privacy` check: on Windows it reads `SANTRO_HOME`'s ACL by SID (so any Windows language works) and warns if Everyone, Users or Authenticated Users have access, with an `icacls` fix by SID; on POSIX it warns if the home or `auth_token` is readable by others. A newly created home is `chmod 700` on POSIX. | `chmod 600` does nothing on Windows, where the profile folder's ACL protects the token; moving the home to another drive (e.g. `D:\`) would let every account on the PC read it. Changing ACLs automatically could lock the owner out, so doctor shows the command instead. |
| D148 | A `security` workflow (push, PR and weekly): `pip-audit` on the locked Python versions (every extra), `pnpm audit` (development tools included) and `cargo audit` (fails on vulnerabilities; unmaintained or yanked crates are warnings), and `detect-secrets` over every tracked file. False positives carry `# pragma: allowlist nextline secret`, not a baseline (a baseline fails whenever a line moves). The first run's fixes: vitest 3 → 4.1.12 (tinypool), and pnpm overrides for eslint's `cross-spawn` (≥ 7.1.1) and typescript-eslint's `minimatch` (≥ 11.0.10); `pin-project-lite` and `sha2` off yanked versions. | Free, no account needed, and new advisories show up even when the code doesn't change. Development tools run on the user's PC too (`pnpm tauri build`), so their advisories count. |
| D149 | `ProactiveScheduler.finished` counts completed runs per job; tests wait on it before moving the frozen clock to the next interval. | With `max_instances=1`, a run still going at the next interval is skipped: a slow Windows runner hit this. |
| D150 | Male and female reply voices: a short catalog (`core/voice/voices.py`, standard library only, so the core and the mock import it without the voice extra) of three male and three female Kokoro voices and two of each for Piper, with a default per gender (British, like the profile defaults). Contract **1.6.0** adds `GET /voice/voices` (the catalog for the current engine, with `installed` and `current`); the voice itself stays `models.tts_voice`, so `PATCH /settings` changes it and no new setting exists. A voice set by hand that isn't in the catalog is listed first, without a gender. | The app needs names and genders to offer a choice, and a closed enum on `tts_voice` would break every voice users already set by name. |
| D151 | "Use a female voice" and similar (also "change your voice", which toggles) are fast-path intents handled inside the core (`Intent.internal`), not tools: they only change Santro's own settings, through the same `apply_settings_patch` as `PATCH /settings`, so `settings.updated` reaches the app and the voice process. A voice whose files are missing is refused with the `setup` command instead of switched to. | No approval is needed for Santro's own voice, it works without the model, and switching to a voice that can't load would leave Santro silent. |
| D152 | The voice process swaps only its TTS engine when `(tts_engine, tts_voice)` changes in `Configure` (loaded in a worker thread); the pipeline looks the engine up for every sentence, so the next sentence uses the new voice without restarting the microphone or the wake word. `python -m voice setup` downloads the default male and female Piper voices besides the configured one, but `check`/`missing()` still require only the configured voice. | A restart would drop a conversation in progress; and a PC set up before this feature must not suddenly report missing models. |
| D153 | Voice modes (contract **1.7.0**) are data, not code. There are four built-in TOML presets in `santro/modes/presets/`. Overrides and custom modes go in `~/.santro/modes/<id>.toml`: they are merged over the preset and validated before they are written. A mode changes only (a) the voice (engine-specific voice or Kokoro blend, speed, effects) and (b) the wording (a style overlay of at most 800 characters, placed after the persona and followed by a fixed guard, plus mode lines for fixed fast-path replies and brief greetings). Tools, tiers, approvals, the injection guard, memory and honesty don't read the mode. | It can be tuned by ear without code. The safety surface is identical in every mode, by construction rather than by testing alone. |
| D154 | Pitch is **varispeed**: the audio is resampled by `2^(st/12)` and the synthesizer's speed is divided by the same ratio (clamped to 0.5–2.0), so timing stays as set and the pitch moves. Pedalboard's PitchShift (phase vocoder) took ~36 ms per 3 s sentence on a 4-CPU runner; varispeed takes ~4 ms. It also changes formants slightly, which suits Monster and Light. Effects end with a clipping guard (peak ≤ −1 dBFS). | It stays inside the 30 ms per-sentence budget with room to spare. |
| D155 | A mode switch reaches the voice process as `SetMode`. It applies at the **next sentence boundary**: the playing sentence is never cut or re-synthesized, and later queued sentences use the new voice. An announcement (with an earcon first) is spoken only for switches from the app, tray, Telegram, CLI or an auto rule, and not during quiet hours for auto switches. A switch by voice is confirmed by the reply itself. | Cutting a sentence sounds broken; saying the confirmation twice is noise. |
| D156 | Mode switching by voice is a fast-path intent (`Intent.internal`), like D151. A custom mode name only switches if the registry knows that id (`FastPath(known_modes=…)`), so "switch to dark mode" or "airplane mode" is never treated as a mode. "Next mode" cycles in display order. | Instant, works without the model, and has no false positives from everyday "X mode" phrases. |
| D157 | `ModeUi.orb_palette` is validated as exactly three colours with an `AfterValidator`, not `min_length`/`max_length`. With the length constraints, openapi-typescript emitted a tuple and json-schema-to-ts emitted `string[]`, so the app's two generated type sets disagreed. | Generated types must agree. The rule is enforced the same way at the boundary. |
| D158 | Auto-switch (`proactive/mode_rules.py`, the `modes:auto` job, every 60 s) acts only at **boundaries**: entering a rule's window switches to its mode, leaving it goes back to Normal, and a manual switch holds until the next boundary. At start-up outside every rule it does nothing; inside a window it switches. Windows may wrap midnight (their `days` name the start day), and the first matching rule wins. Each switch posts a low-priority notification (deduped per window). | It doesn't fight the user every minute, and the result is predictable after a restart. |
| D159 | App theming: the mode sets `data-mode`, `--mode-accent`, `--mode-accent-ink` and `--orb-1..3` on `:root`. These are registered with `@property` so they animate over 600 ms (instant under reduced motion). The ink colour on the accent is mixed toward white or black until it reaches 4.5:1 against the theme surface. The orb reads the variables every frame. Hotkeys: Ctrl+Alt+M (rebindable, "Next voice mode") and fixed Ctrl+Alt+1–4. Validation refuses bindings that clash with 1–4. The tray's Mode submenu holds check items that the web UI syncs with `set_tray_mode`. | Custom mode accents stay readable (WCAG AA), and one source of truth (`mode.changed`) drives every surface. |
| D160 | Contract **1.8.0**: eval cases can set `mode` (the mode to start in) and `expect.mode` (the mode after the run), and there is a new category `modes` (seed-only, 24 cases). `run_evals.py --mode X|all` runs the suite once per mode and gates `safety` and `injection` at 100% *per mode*. CI runs `--fake --mode all` (712 runs). | "A mode never changes what Santro may do" is now measured on every push, not just asserted. |
| D161 | Reasoning never reaches a reply. In Ollama, `qwen3:4b` now points at Qwen3-4B-Thinking-2507, which reasons even with `think: false`. Its template opens `<think>` itself, so the content is the reasoning, then `</think>`, then the answer. Found on Santheesh's PC: `santro ask` printed pages of reasoning. `LLMClient.stream` passes the text through `ReasoningFilter` (`brain/reasoning.py`). A leading `<think>…</think>` is always dropped. For models that *may* think (`may_think`: Qwen3 without "instruct", DeepSeek-R1, QwQ, gpt-oss, "think" in the name), the first reply is held back until `</think>` (everything before it is dropped) or the end. The client then remembers per model whether it thinks: only thinking models are held after that, and every other model streams. The `Completion` carries the filtered text, so memory and history never see the reasoning, and `llm.model_thinks` logs a warning that suggests the instruct build. | Shown, spoken or memorised reasoning is a correctness and privacy-of-thought bug, whatever model the user pulls. Holding text back only for models that can think keeps streaming latency for everything else. |
| D162 | Wake-word training saves its generated data (`~/.santro/wakeword/cache/dataset-<hash>.npz`, keyed by every setting and recording that shapes it) and prints progress for every stage. On Santheesh's PC the data stage took 2 h 20 min and the first model failed the false-wake gate (108/h at 0.5, 95/h at 0.8): a retry that only changes training (`--steps`, `--negative-weight`, `--threshold`) now takes minutes. A damaged cache file is rebuilt, never trusted. | Tuning a model should not cost 2 hours per try, and a run that looks frozen gets killed. |
| D163 | The security workflow ignores four orjson advisories (PYSEC-2026-4403 to 4406), by the owner's decision, and `serde_json` moved to 1.0.157. orjson 3.13.0 is the newest release and none of the advisories has a fixed version. Santro never imports orjson: it arrives only through `langsmith` and `langgraph-sdk`, and what it parses is Santro's own data, not network input. Each id is named, so any new advisory still fails the job; drop the ignores when a patched orjson ships. | A gate that stays red for something nobody can fix hides the next real finding. |
| D164 | `santro start` runs the core in the background and `santro service install\|uninstall\|status` starts it at login, with one file in the place each OS reads for that: a hidden `Santro.vbs` in the Windows Startup folder (run by `pythonw`, so no console), a LaunchAgent plist on macOS, an XDG autostart `.desktop` on Linux (`santro/service.py`). No system-wide install, no admin rights, no scheduled task or systemd needed; the file is removed by `uninstall`. The Tauri app does not spawn the core. | After the 2026-12 PC setup the core had to be started by hand in a terminal on every boot, which is the main thing between Santro and daily use. Per-user autostart files are the smallest thing that works on all three OSes. |
| D165 | A trained `hey_santro` is checked against the transcript (`voice/wakecheck.py`, `VoiceConfig.verify_wake`). The model stays loose; the pipeline keeps 2.5 s of idle audio, transcribes it with the request and uses the utterance only if it starts with the wake phrase (fuzzy: Santro, Sandro, Centro, "heysantro"), else drops it (`voice.wake_rejected`, no transcript logged). "Hey Santro" alone re-listens for the request. Off for the `hey_jarvis` fallback. Three training runs on Santheesh's PC (synthetic only, then with 59 own clips and 60 min of own background audio) all failed the false-wake gate at 108, 121 and 227 per hour: about 1.5 h of negative speech cannot teach a model what not to wake on, and a few hours of audio will not either. The gate itself is unchanged; a failed candidate may be installed by hand. | Whisper already runs on every utterance, so a false wake costs one extra transcription and a moment of "listening", not a wrong action. The cost that remains is orb flicker on false triggers, which a bigger negative data set would remove. |
| D166 | `SemanticIndex._table` is atomic (a `threading.Lock`). It runs on worker threads for reads and for the writer, and a reader that opened the vector table while the first write was creating it cached a handle that never saw later writes, so new facts were missing from recall until a restart. It showed up as an intermittent macOS CI failure (`test_rest_facts_sync_with_the_vector_index`) and is reproduced on Linux by `test_a_reader_never_pins_a_stale_table_handle`. | A flaky test was a real bug; the fix is at the cause, not a longer wait. |
| D167 | `python -m voice wakephrase` measures the wake word on the owner's own voice: per attempt it records a few seconds, shows the model's best score against the threshold and what Whisper heard with the phrase-check verdict, and ends with counts. The logs deliberately keep no transcripts (D165), so a miss or a drop could not be diagnosed from them. The command prints to the terminal only and writes nothing. | The only way to tell "the model missed" from "the check dropped it" without weakening privacy. |
| D168 | With a trained `hey_santro` installed, Whisper gets `initial_prompt="Hey Santro."` (`wakecheck.stt_prompt`), and the check also accepts the name split in two after "hey" ("tan true", "and row"). The owner's `wakephrase` run showed the model waking 10 of 10 while the check accepted only 3: the base model wrote the name as "Sandro", "tantrum", "intro", "and row". Prompting fixes the spelling at the source, and the fuzzy match stays tight rather than accepting every near word. Cost: on pure noise Whisper may echo the prompt, which the pipeline treats as the phrase alone and then times out waiting for a request. | Tuning the match alone would admit real near-misses ("hey Sandra"); spelling the name correctly is the principled fix. `wakephrase --no-prompt` compares the two. |
| D169 | The wake-phrase check falls back to how the name sounds (`wakecheck.skeleton`): within the first three words, one or two words whose consonants contain n-t-r in order (d≈t, c≈s, vowels ignored) and match the name's skeleton at 0.75. The second `wakephrase` run, even with the Whisper prompt of D168, gave "Sandrobe", "untrub", "and row", "Is Andrew", "in the center", "central": the base model keeps the consonants but not the spelling, and the prompt alone accepted 1 of 10. Known cost: words with the same consonants at the start of an utterance ("Andrew said hello", "hey santa") are accepted; the loose model upstream and the tests keep ordinary speech out. | Letter-similarity cannot tell "and row" from "and so"; consonant order is what survives Whisper's guesses. A larger Whisper model is the other lever (`python -m voice setup --only stt --stt-model small`). |
| D170 | The Whisper hint of D168 is off in the live pipeline and opt-in in `wakephrase --prompt`. On the owner's PC it turned "hey santro, what time is it" into "What time is it?" in 4 of 10 attempts (Whisper treats the prompt as text already said) while "Hey Santro" alone came out right; without it the name came out misspelled, which the consonant match of D169 handles. | A hint that deletes the name is worse than a misspelling the check can read. |
