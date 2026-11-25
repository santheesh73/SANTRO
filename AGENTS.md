# AGENTS.md — standing rules for Codex

## Project

**Santro** is a private, local-first, Jarvis-style AI assistant that runs entirely on the user's
PC. It has two halves:

- **Santro Core** (Python, owned by Claude Code): the daemon on `127.0.0.1:7777` with the brain,
  memory, Tool Gateway, voice and proactive engine.
- **Clients and plug-ins** (owned by you, Codex): the Tauri desktop app, the Telegram bot, the
  CLI, some tool servers, the jobs watcher, brief sections, eval cases and the setup scripts.

The two halves talk **only** through `contracts/CONTRACT.md`. Machine-readable versions:
`contracts/openapi.yaml` (REST) and `contracts/events.schema.json` (WebSocket events). Generate
TypeScript types from those files and don't hand-write them.

## Your paths (contract §12)

- `app/`
- Tool servers `notes`, `media`, `web`, `apps` in `core/santro/tools/servers/<name>_server.py`, plus
  their OS adapters in `core/santro/tools/servers/_os/`
- `core/santro/interfaces/telegram_bot.py`, `core/santro/interfaces/cli.py`
- `core/santro/proactive/watchers/jobs.py`
- `core/santro/proactive/briefs/sections/*`
- `core/evals/golden/*.yaml`
- `scripts/setup.ps1`, `scripts/setup.sh`, `scripts/benchmark.py`

Write the tests for your own modules (servers: `core/tests/tools/test_<name>_server.py`). A file
in your area that starts with `# OWNER: Codex — stub` is a placeholder Claude Code created; replace
it freely.

## Never

- **Never edit `contracts/`.** To change the contract, append a request to
  `contracts/REQUESTS.md`:
  ```
  ## REQ-NNN — <title>
  - Why:
  - Proposed change:
  - Breaking: yes/no
  ```
  Claude Code accepts or rejects it and bumps the version.
- Never edit Claude Code's paths (everything else under `core/`, `scripts/{mock_server,dev,
  check_contract}.py`, `docs/`, `models/`, CI and the root config files). The root `README.md` is
  Claude Code's too; propose README sections through `REQUESTS.md`.
- Never bind anything to `0.0.0.0`, add telemetry, or call a cloud service by default.

## Develop against the mock server

```bash
uv sync                                    # once, from the repo root
uv run python scripts/mock_server.py       # http://127.0.0.1:7777/api/v1
uv run python scripts/mock_server.py --speed 0.2 --approval-ttl 30
```

- Token: `dev-token` (`Authorization: Bearer dev-token`, WebSocket `?token=dev-token`). The mock also
  writes it to `~/.santro/auth_token` if that file is missing, so the app can read the token the same
  way it will with the real core.
- Scripted runs by message content: `approve` (add `shell` for an app-only `dangerous` approval),
  `fail`, `slow` (10 s, for cancel), anything else (normal streamed reply).
- `POST /api/v1/voice/ptt/start` → `/voice/ptt/stop` plays a full voice cycle (`voice.state`,
  `voice.level`, `stt.*`, a voice run, TTS levels).
- Debug endpoints (mock only): `POST /api/v1/mock/notify`, `/mock/voice-cycle`, `/mock/error`.
- The real core speaks the same contract: `uv run santro` (token in `~/.santro/auth_token`, a
  random 64-character hex string; the core replaces a `dev-token` left there by the mock). Until
  P2, runs end with `unavailable` and voice reports `available: false` with a `reason`; show those
  states in the UI.
- Clients must check the `X-Santro-Contract` header and `hello.contract_version`, and show a
  blocking "Core/App version mismatch" screen on a **major** mismatch.

## Tests

```bash
cd app && pnpm test                         # app
cd core && uv run pytest tests/tools -k <server>   # your tool servers
```

## Workflow

- Branches: `codex/C<n>-<slug>`. Conventional Commits (`feat(app): …`, `fix(notes): …`).
- **Dependencies on Claude Code:** the tool server SDK (`santro.tools.sdk`) **landed in P4**.
  Read `docs/TOOLS.md`; C5 (tool servers) can start once P4 is on `main`. The built-in
  `fs`, `shell` and `browser` servers (P5, `core/santro/tools/servers/`) are working references;
  reuse `santro.tools.sandbox` for path containment instead of writing your own. The proactive SDK
  (`santro.proactive.sdk`) **landed in P9**: C9 (the `jobs` watcher in
  `core/santro/proactive/watchers/jobs.py` and brief sections in
  `core/santro/proactive/briefs/sections/<name>.py`, each exposing `async def build(ctx)`) can
  start. Read `docs/PROACTIVE.md`. The Telegram bot should send each `notification` event whose
  `delivered_via` includes `"telegram"`; the core decides routing (priority, quiet hours, away).
- **Contract 1.1.0 (voice devices).** Settings now has `voice.input_device` / `output_device`
  (`string | null`), and `GET /voice/devices` returns `{input, output}` lists of
  `{id, name, default}` (503 without the voice extra). Show them in Settings → Voice and save the
  chosen `id` as-is. `docs/VOICE.md` explains states, push-to-talk and barge-in for the orb UI.
- **Contract 1.2.0 (eval fixtures, P10).** Golden cases (`core/evals/golden/<category>.yaml`, yours)
  may carry `fixtures: {<tool>: <result>}`, which is what a simulated tool returns. Use it to plant
  injections in emails and pages. Grading rules are in contract §8 and `docs/EVALS.md`. Claude Code's seed cases live in `core/evals/seed/` and run alongside yours;
  case ids must be unique across both, so prefix yours with the category (e.g. `apps-001`). Check every
  new case with `uv run python core/evals/run_evals.py --fake`: in fake mode, every failure is a
  problem in the case. CI runs that on each push. `santro doctor --json` prints the self-check as
  `[{name, status: ok|warn|fail, detail, fix}]` if the app wants to show it.
- **P11: the app was checked against the real core** (`docs/integration/README.md`). It found no
  mismatches. Two things to do after rebasing:
  - Run `pnpm gen:types` (contract 1.2.1 only adds things).
  - Update `tests/e2e/connection.spec.ts`, which expects `"1.0.0"`.

  For e2e tests against a real scripted core, run
  `uv run python scripts/e2e_smoke.py --fake --serve --port 17777`. It prints the token, and
  `slow please` gives you a run to cancel.
- **Fast-path tool names.** Santro's fast path (no LLM, under 300 ms) calls these exact tools. Your
  servers must expose them with these names and arguments (`santro.brain.fastpath.FAST_PATH_TOOLS`).
  All are `safe` tier except `notes.list_todos` (`read`):

  | Tool | Args | Tool | Args |
  |---|---|---|---|
  | `apps.launch` | `{name}` (canonical id, e.g. `vscode`, `chrome`, `spotify`, `terminal`) | `media.mute` | `{muted: bool}` |
  | `apps.close` | `{name}` | `media.play` · `media.pause` | `{}` |
  | `apps.open_url` | `{url}` | `media.next` · `media.previous` | `{}` |
  | `apps.lock_screen` · `apps.show_desktop` | `{}` | `notes.add_todo` | `{text}` |
  | `media.set_volume` | `{level: 0..100}` | `notes.list_todos` | `{}` → JSON list of strings or `{text, done}` |
  | `media.change_volume` | `{delta: -100..100}` | `notes.create` | `{title, body}` |
- Follow the tool SDK rules in contract §6: honest tiers, `untrusted_output=True` for external
  content, `ToolError` codes, OS code only in `_os/` adapters.
