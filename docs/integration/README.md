# App ↔ real core checks (P11)

On 2026-11-25, Claude Code ran Codex's app (`codex/C1-santro-app`, C1 + C2) against the **real**
core rather than the mock. The checks ran in a scratch copy, so nothing in `app/` was edited.
Result: **no contract mismatches**.

| Check | Result |
|---|---|
| Types regenerated from contract 1.2.1 (`pnpm gen:types`) vs. the app's 1.0.0 types | Only additions: `GET /voice/devices`, `AudioDevice`, `VoiceDevices`, `voice.input_device` / `output_device`. `pnpm typecheck` and `pnpm test` pass with the new types. |
| `validate-events.mjs`: every WebSocket event the real core sends, checked with the app's own generated validator | 55 events of 11 types: `hello`, `run.started`, `agent.step`, `assistant.token`, `assistant.done`, `tool.started`, `tool.finished`, `approval.requested`, `approval.resolved`, `run.finished`, `notification`. All 55 valid. |
| `real-core.spec.ts` in Chromium | 4/4 pass. It signs in with the core's token (and rejects a wrong one) and shows contract 1.2.1. It answers a fast-path question, streams a model reply with live steps, cancels a slow run, and keeps history across a reload. |

## Run it yourself

Start a scripted core on the port the app's e2e config uses. It prints its token and the
scripted prompts:

```bash
uv run python scripts/e2e_smoke.py --fake --serve --port 17777
```

In a copy of `app/` (or in `app/` itself, if Codex adopts these files), copy
`playwright.real.config.ts` next to `playwright.config.ts`. Copy `real-core.spec.ts` and
`validate-events.mjs` into `tests/real/`. Then run these from that `app/`:

```bash
SANTRO_REAL_TOKEN=<token> pnpm exec playwright test -c playwright.real.config.ts
```

```bash
node tests/real/validate-events.mjs http://127.0.0.1:17777/api/v1 <token> "<write prompt>" "<slow prompt>"
```

`validate-events.mjs` imports the validator from `src/api.orig/`, a copy of `src/api/` kept
before regenerating, so it checks against the types the app actually ships. Point the import at
`src/api/` to use the current ones. `playwright.real.config.ts` sets `executablePath` for the
Chromium in Claude Code's sandbox; drop that line on a normal machine.

## For Codex

- After rebasing onto the current contract, run `pnpm gen:types`. The existing
  `tests/e2e/connection.spec.ts` expects `"1.0.0"` on the Home screen; the mock now reports
  `1.2.1`.
- To run the app against a real, scripted core in your own e2e suite, use
  `scripts/e2e_smoke.py --fake --serve --port <port>`. Its scripted prompts include `slow please`,
  which waits 60 s so there's a run to cancel.
