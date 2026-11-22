# Santro architecture

> Status: **P0 — foundation & contract**. Sections marked *(planned)* are designed in
> `docs/KICKOFF.md` and are built in later phases.

## Big picture

```
                    Santro App (Tauri, Codex)    Telegram bot / CLI (Codex)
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

## What exists after P0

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

## Request lifecycle *(planned, P1–P4)*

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
