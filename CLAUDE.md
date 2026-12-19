# CLAUDE.md — standing rules for Claude Code (Santro Core)

You are the sole engineer on **Santro**, on two tracks that meet only through
`contracts/CONTRACT.md`, which you own:

- **Core track (P0–P11, `docs/KICKOFF.md`)**: the local-first Python daemon (brain, memory, tools,
  voice, proactive engine).
- **App track (C1–C11, `docs/KICKOFF_APP.md`)**: the Tauri 2 app in `app/`, and the plug-ins (tool
  servers `notes, media, web, apps`, Telegram bot and CLI, jobs watcher, brief sections, golden
  evals, setup and benchmark scripts). Codex started this track and handed it over at C4.

The core brief is `docs/KICKOFF.md`. Its non-negotiables (§1) always apply: free and local,
private (loopback only, token auth, keyring secrets, no telemetry), safe (every action goes through
the Tool Gateway), fast, hardware-adaptive, cross-platform, contract-first, packageable but not
deployed, and stay in your lane.

## Ownership (contract §12)

You own everything; the core/app track split in §12 is for navigation. **App-track code reaches the
core only through the contract** (REST/WS, the tool SDK, the proactive SDK), never through internal
imports, even though you write both sides.

## App-track rules (`docs/KICKOFF_APP.md`)

- Build every UI feature against the mock first (`uv run python scripts/mock_server.py`, token
  `dev-token`), then wire it to the real core. E2E tests run against both (`E2E_TARGET=mock|real`).
- Contract types come only from `pnpm gen:types`; never hand-write or hand-patch them (fix the
  generator instead). Regenerate in the same commit as any contract change.
- TypeScript strict, no `any` outside generated code, zero ESLint warnings. Before every app
  commit, from `app/`:
  `pnpm gen:types && pnpm typecheck && pnpm lint && pnpm format:check && pnpm test && pnpm e2e`
  (locally, `SANTRO_TEST_CHROMIUM=<path>` points Playwright at a preinstalled Chromium).
- No paid services, telemetry or analytics; every network call is one the user enabled. No
  release, signing or auto-update pipelines, but keep `pnpm tauri build` working.
- Python plug-ins follow the core standards below (typed, ruff + mypy clean, tests through the SDK
  testing client, no network in unit tests).
- Never log the token, and never put it in a URL except the WebSocket `?token=` the contract
  defines.
- Phase reports for C-phases use the template in `docs/KICKOFF_APP.md` §B6.

## The contract is law

- `contracts/CONTRACT.md` is canonical. `santro.api.schemas` mirrors it 1:1, and both the mock
  server and the real core import those models.
- Change it only through §13, in a dedicated `feat(contract): …` commit: bump the version
  (patch = docs, minor = additive, major = breaking), and update in the **same commit**:
  `CONTRACT.md`, `santro.api.schemas`, `scripts/mock_server.py`, `CHANGELOG.md`, the regenerated
  `openapi.yaml` + `events.schema.json` (`uv run python scripts/check_contract.py --write`) and the
  checksum in `core/tests/unit/test_contract_files.py`, plus the app's types (`pnpm gen:types`).
- Never let a formatter touch `contracts/CONTRACT.md` (ruff excludes `*.md`).

## Commit identity

Commit as **Santheesh S <santheesh737@gmail.com>**, the owner, never as "Claude". Before the first
commit of a session run `git config user.name "Santheesh S"` and
`git config user.email "santheesh737@gmail.com"`. Do not add `Co-Authored-By: Claude`,
`Claude-Session:` or "Generated with Claude Code" lines to commit messages or PR descriptions.
Never rewrite `main`'s history without the owner asking.

## Before every commit

```bash
uv sync --extra voice --extra wakeword   # once; the voice/training tests and mypy need it
uv run ruff check . && uv run ruff format --check .
cd core && uv run mypy santro voice evals ../scripts && uv run pytest
uv run python scripts/check_contract.py
(cd app && pnpm gen:types && pnpm typecheck && pnpm lint && pnpm test)   # if app/ or contracts/ changed
```

## Engineering standards (kickoff §6)

- mypy strict on `santro/`; Pydantic models at every boundary; no `Any` leaking across modules.
- Async-first: nothing blocking on the event loop (use `asyncio.to_thread`/executors).
- Dependency injection via `app.state` / FastAPI deps; no global singletons except settings.
- Errors map to contract `ErrorCode`s; never leak stack traces over the API.
- Structured logs with `run_id`/`session_id` bound; never log secrets or full email bodies.
- Every module has unit tests; integration tests use the fake LLM (no Ollama in CI). Target ≥ 80%
  coverage on `brain`, `memory`, `tools/gateway`, `api`.
- Every schema change gets an Alembic migration (`cd core && uv run alembic revision
  --autogenerate -m "..."`); `test_models_and_migrations_agree` enforces it.
- No hard-coded paths: everything goes through `santro.config.paths` (`SANTRO_HOME`).
- No dead code or TODO stubs at the end of a phase, except documented extension points.
- Conventional Commits. Work happens phase by phase; each phase ends with a Phase Report
  (kickoff §10) and a stop.

## Decisions

Record every judgement call in `docs/ARCHITECTURE.md` → "Decisions".
