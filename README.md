# Santro

A private, local-first, Jarvis-style AI assistant that runs entirely on your own PC. It's free,
works offline by default, and has no telemetry.

| Part | What it is | Status |
|---|---|---|
| **Santro Core** (`core/`) | Python daemon on `127.0.0.1:7777`: brain, memory, tools, voice, proactive engine | P10 — evals & hardening |
| **Santro App** (`app/`) | Tauri desktop app | built in parallel |
| **Contract** (`contracts/`) | The single interface between the two | v1.0.0 |

## Quick start (development)

You need [uv](https://docs.astral.sh/uv/). uv installs Python 3.12 automatically.

```bash
uv sync                                  # install the core + dev tools
uv run santro init                       # create ~/.santro (config, auth token, database)
uv run santro doctor                     # check Ollama, models, mic, keyring, port, database
uv run python scripts/mock_server.py     # contract mock on http://127.0.0.1:7777/api/v1
```

Try the mock:

```bash
curl http://127.0.0.1:7777/api/v1/health
curl -H "Authorization: Bearer dev-token" http://127.0.0.1:7777/api/v1/sessions
```

Run the real core instead of the mock (same contract, real SQLite storage):

```bash
uv run santro                            # = santro serve, on http://127.0.0.1:7777/api/v1
curl -H "Authorization: Bearer $(cat ~/.santro/auth_token)" http://127.0.0.1:7777/api/v1/sessions
```

The brain needs [Ollama](https://ollama.com) running locally with your profile's models
(`lite`: `qwen3:4b`; `balanced`: `qwen3:8b` + `qwen3:1.7b`; `turbo`: `qwen3:14b` + `qwen3:1.7b`):

```bash
ollama pull qwen3:4b
ollama pull nomic-embed-text      # embeddings for memory (balanced/turbo: bge-m3)
```

Santro remembers durable facts you tell it (`/memory/facts`, editable in the app) and can index
folders you choose: set `[ingest] folders = ["~/Documents/notes"]` in `santro.toml`.

Built-in tools: files (`fs`) and commands (`shell`) only inside `[fs] allowed_roots`, and only
programs in `[shell] allowlist`. Every write or dangerous action asks first. The web tools need
Chromium once:

```bash
uv run playwright install chromium
```

Voice is optional too: `uv sync --extra voice`, then `uv run python -m voice setup` (models,
once). Say "hey jarvis" until you train "hey santro" (`models/wakeword/README.md`, ~40 min on a
desktop CPU); see `docs/VOICE.md`.

GitHub and Gmail/Calendar are optional. Connect them once (credentials go to the OS keyring);
`docs/INTEGRATIONS.md` has the setup steps and a manual check:

```bash
uv run santro auth github
uv run santro auth google --client-secrets client_secret.json
uv run santro auth status
```

Once connected, the watchers in `settings.toml` (`[watchers.github_ci] repos`,
`[watchers.email_vip] senders`, `[watchers.calendar]`) notify you, and the morning and evening
briefs run at `[briefs] morning_time` / `evening_time`; see `docs/PROACTIVE.md`.

Without Ollama, fast-path commands ("open vs code", "what's the time") still work, other messages
fail with `unavailable`, and `/health` reports `degraded`. To try everything offline with a
scripted model, run `SANTRO_LLM_PROVIDER=fake uv run santro`.

## Configuration

- Everything lives in `SANTRO_HOME` (default `~/.santro`): `santro.toml`, `auth_token`,
  `santro.db`, logs and models. See contract §0.
- `santro.example.toml` documents every setting. Override any key with an environment variable:
  `SANTRO__VOICE__ENABLED=false`.
- The hardware profile (`turbo` / `balanced` / `lite`) comes from `~/.santro/benchmark.json`.
  Without it, Santro starts on `lite`.

## Checks

```bash
uv run ruff check . && uv run ruff format --check .
cd core && uv run mypy santro voice evals ../scripts && uv run pytest
uv run python scripts/check_contract.py
```

## Docs

- `contracts/CONTRACT.md`: the API, events, SDKs and ownership.
- `docs/ARCHITECTURE.md`: design and decisions.
- `docs/TOOLS.md`: writing tool servers, and the built-in tools.
- `docs/INTEGRATIONS.md`: connecting GitHub and Google, with a manual check.
- `docs/VOICE.md`: the voice process, setup, tuning and a manual test with latency logging.
- `docs/PROACTIVE.md`: watchers, briefs, notification routing, and writing plug-ins.
- `docs/EVALS.md`: running the evals, grading rules, and writing golden cases.
- `docs/KICKOFF.md`: the full project brief.
- `CLAUDE.md` / `AGENTS.md`: rules for the two coding agents.

## License

MIT. See `LICENSE`.
