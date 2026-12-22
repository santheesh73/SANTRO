# Troubleshooting

**Start here:** `uv run santro doctor`. It checks Ollama and the models, the keyring, port 7777,
the microphone, the database, disk space and the voice models, and prints the fix for each
problem.

**Logs** are in `SANTRO_HOME/logs/` (default `~/.santro/logs/`):

| File | Contents |
|---|---|
| `santro.log` | the core and the tool servers, as JSON lines |
| `voice.jsonl` | the voice process, including per-turn latency |

All of them rotate. Secrets are redacted, so a log is safe to attach to an issue.

## The app says "Core offline"

Santro is not running. Start it with `uv run santro start` (no terminal needed) or run
`uv run santro service install` once so it starts at every login. Ollama must be running too.

| Cause | Fix |
|---|---|
| The core isn't running | `uv run santro` (or `uv run python -m santro`). |
| Wrong token (the app shows "Core rejected the access token") | The app reads `~/.santro/auth_token`. If you set `SANTRO_HOME`, the app must see the same value, or paste the token in Settings. |
| "Santro is already running" | Nothing to do: one Santro runs per PC, and starting it again changes nothing. |
| "another program uses 127.0.0.1:7777" | `santro doctor` says by what. Close that program. |
| `403 permission: Host not allowed` | Something called the core by a name other than `127.0.0.1`, `localhost` or `[::1]` (a LAN IP, a custom hosts-file name). Use `http://127.0.0.1:7777`. This refusal is what stops web pages using DNS rebinding. |
| `santro doctor`: **privacy** warns | Other accounts on this PC can open `.santro` (usually after moving it to another drive). Run the `icacls …` (Windows) or `chmod …` command it prints, then run doctor again. |
| "Core/App version mismatch" | The app and core are on different contract majors. Update both to the same release. |

## Replies fail or are slow

- **`/health` says `degraded` and messages fail with `unavailable`.** Ollama isn't reachable.
  Start it (`ollama serve`) and check `santro doctor`. Fast-path commands ("open vs code",
  "what's the time") keep working without it.
- **"model not found".** Pull the models `santro doctor` lists, for example
  `ollama pull qwen3:8b`.
- **It forgets what you just said, or ignores its tools.** Update Santro: before December 2026 long
  prompts were cut off by Ollama's default context size. Santro now asks for an 8,192-token window
  itself; `ollama ps` should show `8192` under CONTEXT after a message.
- **Slow first reply.** Ollama loads the model into memory on first use, which can take 10–30 s
  from a cold disk. Later replies are faster.
- **Replies take a long time and the log says `llm.model_thinks`.** The model reasons before
  every answer even with thinking off. In Ollama, `qwen3:4b` now points at Qwen's "Thinking" release,
  which behaves this way. Santro hides the reasoning (it is never shown, spoken or remembered), but
  you still wait for it. Use the instruct build: `ollama pull qwen3:4b-instruct`, then set
  `[models] main = "qwen3:4b-instruct"` in `santro.toml` and restart Santro.
- **Always slow.** The profile is too big for this PC. Run `uv run python scripts/benchmark.py`,
  or set `profile = "lite"` in `santro.toml`. CPU-only machines should use `lite`.
- **Wrong routing** ("open X" goes to the model, or the reverse). Run the evals
  (`docs/EVALS.md`); the report's routing table shows the pattern.

## Voice

| Symptom | Fix |
|---|---|
| "Voice needs the voice extra" | `uv sync --extra voice`, then restart Santro. |
| "Voice models missing: …" | `uv run python -m voice setup`. |
| `PortAudio library not found` (Linux) | `sudo apt install libportaudio2`. |
| Santro doesn't react to your voice, or `voice.empty_utterance` in `voice.jsonl` | `uv run --extra voice python -m voice mic` records 3 s and says what Santro hears: **pure silence** (Windows: Settings → Privacy & security → Microphone → "Let desktop apps access your microphone", or a muted mic), **too quiet** (raise the input volume, move closer), or speech. Try another input with `--device "<id from voice devices>"`, then set it as `[voice] input_device`. |
| No microphone, or the wrong one | `uv run python -m voice devices`, then pick one in Settings → Voice (`[voice] input_device`). On Windows/macOS, allow microphone access for the terminal or the app. |
| "The microphone stopped working" | It was unplugged, or the PC slept. Plug it in: Santro tries again every 5 seconds and listens as soon as it is back. |
| Santro says "My AI model isn't running" | Start Ollama (tray icon, or `ollama serve`) and ask again. `run.finished` in `santro.log` names the error code and reason of every failed request. |
| The wake word never triggers | Until you train "hey santro" (`models/wakeword/README.md`), say **"hey jarvis"**. Raise `[voice] sensitivity` (0–1), or use push-to-talk (`ptt_only = true`). |
| It wakes up by itself | Lower `sensitivity`, or retrain with your own negatives (`--negatives-dir`). |
| "The voice process keeps exiting" | It crashed again after 3 restarts and Santro gave up. Read the end of `logs/voice.jsonl`, fix the cause, then start voice again from the app. |
| Slow spoken answers | `uv run python -m voice latency` shows where the time goes (STT, model, TTS). |

## GitHub, Google, keyring

- **Keyring errors** (`NoKeyringError`, "can't store secrets"). On Linux, install and unlock a
  Secret Service keyring (GNOME Keyring or KWallet). Windows and macOS have one built in.
- **"GitHub isn't connected" / "Google isn't connected".** Run `uv run santro auth github` or
  `uv run santro auth google`, then `uv run santro auth status`.
- **401 or 403 from GitHub.** The token expired or lacks access to that repository. Make a new
  fine-grained token (`docs/INTEGRATIONS.md`).
- **Google "access blocked".** Add yourself as a test user on the OAuth consent screen.

## Notifications and briefs

- **No CI or email notifications.**
  - Check that the watcher is enabled and configured (`[watchers.github_ci] repos`,
    `[watchers.email_vip] senders`).
  - On its first run a watcher only records what already exists, so only new items notify.
- **Briefs say "Nothing new to report."** The brief sections are Codex's plug-ins; they appear
  once installed.
- **Nothing spoken at night.** That's quiet hours (`[quiet_hours]`); only high-priority
  notifications speak then.

## Data

- **"database disk image is malformed", or `santro doctor` reports database integrity errors.**
  1. Stop Santro.
  2. Copy the newest file in `~/.santro/backups/` over `~/.santro/santro.db`.
  3. Delete `santro.db-wal` and `santro.db-shm`.
- **Start fresh.** Stop Santro and move `~/.santro` away. Secrets stay in the keyring; remove them
  with `uv run santro auth logout github|google`.

## Check the whole system

```bash
uv run python scripts/e2e_smoke.py   # your models: chat, an approval, the kill switch, a brief
```

Add `--fake` to check everything except the model. Each failing step prints what happened
instead.
