# CLAUDE.md — standing rules for Claude Code (Santro Core)

You are the lead engineer of **Santro Core**: the local-first Python daemon (brain, memory, tools,
voice, proactive engine). Codex builds the Tauri app and some plug-ins in parallel. The two sides
meet only through `contracts/CONTRACT.md`, which you own.

The full brief is in `docs/KICKOFF.md`. Its non-negotiables (§1) always apply: free and local,
private (loopback only, token auth, keyring secrets, no telemetry), safe (every action goes through
the Tool Gateway), fast, hardware-adaptive, cross-platform, contract-first, packageable but not
deployed, and stay in your lane.

## Ownership (contract §12)

You own:
- `contracts/`, `docs/`, root `README.md`, `CLAUDE.md`, `AGENTS.md`, CI and repo config.
- `core/santro/{app,api,bus,sessions,config,storage,observability,brain,memory}`.
- `core/santro/tools/{gateway,trust,registry,sdk}` and the servers `fs, shell, browser, github,
  google`.
- `core/voice/`, `core/santro/proactive/` (engine, sdk, watchers `github_ci, email_vip, calendar`).
- `scripts/{mock_server,dev,check_contract}.py`, `models/wakeword/`, `core/evals/run_evals.py`.

**Never edit** Codex-owned paths: `app/`, servers `notes, media, web, apps` (+ their `_os`
adapters), `core/santro/interfaces/{telegram_bot,cli}.py`, `core/santro/proactive/watchers/jobs.py`,
`core/santro/proactive/briefs/sections/*`, `core/evals/golden/*.yaml`,
`scripts/{setup.ps1,setup.sh,benchmark.py}`. If your code needs one of these files to exist, create
only a stub headed `# OWNER: Codex — stub` and list it in the phase report.

## The contract is law

- `contracts/CONTRACT.md` is canonical. `santro.api.schemas` mirrors it 1:1, and both the mock
  server and the real core import those models.
- Change it only through §13: review a `REQ-…` in `contracts/REQUESTS.md`, bump the version
  (patch = docs, minor = additive, major = breaking), and update in the **same commit**:
  `CONTRACT.md`, `santro.api.schemas`, `scripts/mock_server.py`, `CHANGELOG.md`, the regenerated
  `openapi.yaml` + `events.schema.json` (`uv run python scripts/check_contract.py --write`) and the
  checksum in `core/tests/unit/test_contract_files.py`.
- Never let a formatter touch `contracts/CONTRACT.md` (ruff excludes `*.md`).

## Before every commit

```bash
uv sync --extra voice --extra wakeword   # once; the voice/training tests and mypy need it
uv run ruff check . && uv run ruff format --check .
cd core && uv run mypy santro voice evals ../scripts && uv run pytest
uv run python scripts/check_contract.py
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
