# Santro

A private, local-first, Jarvis-style AI assistant that runs entirely on your own PC. It's free,
works offline by default, and has no telemetry.

| Part | What it is | Status |
|---|---|---|
| **Santro Core** (`core/`) | Python daemon on `127.0.0.1:7777`: brain, memory, tools, voice, proactive engine | P1 — API, bus, sessions |
| **Santro App** (`app/`) | Tauri desktop app | built in parallel |
| **Contract** (`contracts/`) | The single interface between the two | v1.0.0 |

## Quick start (development)

You need [uv](https://docs.astral.sh/uv/). uv installs Python 3.12 automatically.

```bash
uv sync                                  # install the core + dev tools
uv run santro init                       # create ~/.santro (config, auth token, database)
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

Until the brain lands (P2), messages start a run that finishes with `unavailable`, and `/health`
reports `degraded`.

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
cd core && uv run mypy santro ../scripts && uv run pytest
uv run python scripts/check_contract.py
```

## Docs

- `contracts/CONTRACT.md`: the API, events, SDKs and ownership.
- `docs/ARCHITECTURE.md`: design and decisions.
- `docs/KICKOFF.md`: the full project brief.
- `CLAUDE.md` / `AGENTS.md`: rules for the two coding agents.

## License

MIT. See `LICENSE`.
