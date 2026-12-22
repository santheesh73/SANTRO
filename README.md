# Santro

A private, local-first, Jarvis-style AI assistant that runs entirely on your own PC. It's free,
works offline by default, and has no telemetry.

| Part | What it is | Status |
|---|---|---|
| **Santro Core** (`core/`) | Python daemon on `127.0.0.1:7777`: brain, memory, tools, voice, proactive engine | P0–P11 built |
| **Santro App** (`app/`) | Tauri 2 desktop app, plus plug-ins (`docs/KICKOFF_APP.md`) | C1–C11 built |
| **Contract** (`contracts/`) | The single interface between the two | v1.10.0 |

## Quick start

You need [uv](https://docs.astral.sh/uv/) (it installs Python 3.12 for you) and
[Ollama](https://ollama.com).

**1. Install and check.** Install the core with voice:

```bash
uv sync --extra voice
```

Create `~/.santro` (config, auth token, database):

```bash
uv run santro init
```

Check everything, and get the fix for each problem:

```bash
uv run santro doctor
```

**2. Pull your profile's models.** The profile comes from `~/.santro/benchmark.json`, written
by the setup scripts (`scripts/setup.ps1`, `scripts/setup.sh`), or from `profile = …` in
`santro.toml`. Without either, Santro uses `lite`.

| Profile | For | Pull |
|---|---|---|
| `lite` | any CPU | `ollama pull qwen3:4b-instruct` and `ollama pull nomic-embed-text` |
| `balanced` | NVIDIA 4–7 GB, Apple Silicon ≥ 16 GB | `qwen3:8b`, `qwen3:1.7b`, `bge-m3` |
| `turbo` | NVIDIA ≥ 8 GB | `qwen3:14b`, `qwen3:1.7b`, `bge-m3` |

**3. Run it.** This serves `http://127.0.0.1:7777/api/v1`:

```bash
uv run santro
```

To run it without keeping a terminal open, start it in the background, or have it start at
every login (a small file in your Startup folder, LaunchAgents or autostart; remove it any time):

```bash
uv run santro start
uv run santro service install
uv run santro service status
uv run santro service uninstall
```

The app connects with the token in `~/.santro/auth_token`. To check the whole system end to
end (chat, an approval, the kill switch and a brief, on a throwaway home folder):

```bash
uv run python scripts/e2e_smoke.py
```

**4. Optional extras.**

- **Voice.** Download the speech models (once) with `uv run python -m voice setup`. Say
  "hey jarvis" until you train "hey santro" with `models/wakeword/train_hey_santro.py` (about
  40 min on a desktop CPU; see `models/wakeword/README.md`). Say "use a female voice" or "use a
  male voice" to change how Santro sounds, or pick a voice in Settings → Models. Details in
  `docs/VOICE.md`.
- **Web tools.** Install Chromium once with `uv run playwright install chromium`.
- **GitHub, Gmail and Calendar.** Credentials go to the OS keyring; setup is in
  `docs/INTEGRATIONS.md`.

  ```bash
  uv run santro auth github
  ```

  ```bash
  uv run santro auth google --client-secrets client_secret.json
  ```

- **Command line and Telegram.** `uv run santro chat` (or `ask`, `approvals`, `status`, `kill`…)
  talks to the running core; `uv run santro auth telegram` then `uv run santro telegram` puts
  Santro on your phone. See `docs/INTERFACES.md`.
- **Notifications and briefs.** Turn on the watchers in `santro.toml`
  (`[watchers.github_ci] repos`, `[watchers.email_vip] senders`, `[watchers.calendar]`). The
  morning and evening briefs run at `[briefs] morning_time` and `evening_time`. See
  `docs/PROACTIVE.md`.
- **Memory.** Santro remembers durable facts you tell it; you can see and edit them in the app.
  It can also index folders you choose with `[ingest] folders = ["~/Documents/notes"]`.

What Santro may touch:

- Files only inside `[fs] allowed_roots`.
- Programs only from `[shell] allowlist`.
- Every write or dangerous action asks first. Dangerous ones, and anything based on outside
  content, can be approved only in the app.

See `docs/SECURITY.md`.

Without Ollama, fast-path commands still work ("open vs code", "what's the time", "volume
40"), other messages fail with `unavailable`, and `/health` reports `degraded`.

## Configuration

- Everything lives in `SANTRO_HOME` (default `~/.santro`): `santro.toml`, `auth_token`,
  `santro.db` (backed up to `backups/` on every start), logs and models. See contract §0.
- `santro.example.toml` documents every setting. You can override any key with an environment
  variable, for example `SANTRO__VOICE__ENABLED=false`.
- Offline demo with a scripted model:

  ```bash
  SANTRO_LLM_PROVIDER=fake uv run santro
  ```

  Add `SANTRO_FAKE_SCRIPT=script.json` for canned answers (`santro.brain.fake_llm.FakeScript`).

## Development

Install everything, including the dev tools:

```bash
uv sync --extra voice --extra wakeword
```

Run the contract mock for app development; it uses token `dev-token`:

```bash
uv run python scripts/mock_server.py
```

Checks to run before every commit:

```bash
uv run ruff check . && uv run ruff format --check .
cd core && uv run mypy santro voice evals ../scripts && uv run pytest
uv run python scripts/check_contract.py
```

Evals: `--fake` checks the cases and everything except the model. Leave it off to measure your
real models.

```bash
uv run python core/evals/run_evals.py --fake
```

## Docs

| Doc | What's in it |
|---|---|
| `contracts/CONTRACT.md` | The API, events, SDKs and ownership |
| `docs/ARCHITECTURE.md` | Design, and every decision with its reason |
| `docs/SECURITY.md` | What protects you, and the limits |
| `docs/TROUBLESHOOTING.md` | Fixes by symptom |
| `docs/TOOLS.md` | Writing tool servers; the built-in tools |
| `docs/INTEGRATIONS.md` | Connecting GitHub and Google |
| `docs/INTERFACES.md` | The `santro` command line and the Telegram bot |
| `docs/VOICE.md` | The voice process, tuning, a manual latency test |
| `docs/PROACTIVE.md` | Watchers, briefs, notification routing, writing plug-ins |
| `docs/EVALS.md` | Running evals, grading rules, writing cases |
| `docs/integration/` | Checks of the app against the real core (P11) |
| `docs/KICKOFF.md` | The full project brief |
| `CLAUDE.md` / `AGENTS.md` | Rules for the two coding agents |

## License

MIT. See `LICENSE`.
