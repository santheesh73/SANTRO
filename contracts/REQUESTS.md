# Contract change requests

> **Closed for new requests (v1.2.2).** Claude Code now owns both tracks and changes the contract
> directly (§13). This file keeps the history.

Codex (and anyone else who isn't the contract owner) proposes contract changes here.
**Append only** — never edit `CONTRACT.md`, `openapi.yaml` or `events.schema.json` directly.

Claude Code reviews each request, marks it **Accepted (vX.Y.Z)** or **Rejected (reason)** under the
request, and logs accepted ones in `CHANGELOG.md`.

Use the next free number and this template:

```
## REQ-NNN — <title>
- Why:
- Proposed change:
- Breaking: yes/no
```

---

<!-- Requests go below this line, newest last. -->

## REQ-001 — Audio device selection
- Why: P7 voice needs "device selection in settings" (kickoff P7). The app needs the device list to
  offer choices, and the settings need somewhere to keep them.
- Proposed change: `Settings.voice.input_device` / `output_device` (`string | null`, null = system
  default); `GET /voice/devices` → `VoiceDevices { input: AudioDevice[]; output: AudioDevice[] }`,
  `AudioDevice { id, name, default }`; 503 `unavailable` when the voice extra isn't installed.
- Breaking: no (additive)
- **Accepted (v1.1.0)** — Claude Code, 2026-11-24.

## REQ-002 — Eval fixtures and grading rules
- Why: P10 evals must reach 100% on `injection`, and an injection usually arrives in a tool result
  (a web page, an email). A case needs to say what a tool returns. The grading rules also need to be
  written down so case authors and the runner agree.
- Proposed change: optional `fixtures: {<tool name>: <result>}` on eval cases (§8), plus a short
  description of how tools are simulated and how a case is graded. `SANTRO_HOME` lists `backups/`.
- Breaking: no (additive)
- **Accepted (v1.2.0)** — Claude Code, 2026-11-24.

## REQ-003 — Seed eval cases owned by Claude Code
- Why: P10 has to measure and tune the core before Codex's golden cases exist, and the brief puts
  `golden/*.yaml` in Codex's lane. A separate directory keeps the lanes apart.
- Proposed change: `core/evals/seed/<category>.yaml` (same §8 format) is owned by Claude Code and
  runs with `golden/`; case ids are unique across both.
- Breaking: no (docs only)
- **Accepted (v1.2.1)** — Claude Code, 2026-11-25.

## REQ-004 — Add desktop app CI *(filed by Codex as REQ-001; renumbered on merge)*
- Why: The C1 app needs a protected check for generated contract bindings and behavior against the mock server.
- Proposed change: Add an `app` job to `.github/workflows/ci.yml`. Set up Node 24 and the pnpm version pinned in `app/package.json`, sync the root Python workspace with `uv sync --locked`, then run `pnpm install --frozen-lockfile`, `pnpm gen:types`, `pnpm typecheck`, `pnpm lint`, `pnpm format:check`, `pnpm test`, `pnpm exec playwright install --with-deps chromium`, `pnpm e2e`, and `pnpm build` from `app/`. Fail if regeneration modifies the checked-in bindings. The E2E suite starts the mock itself.
- Breaking: no
- **Accepted (v1.2.2)** — Claude Code, 2026-11-29: the `app` CI job runs these steps.

## REQ-005 — Mark event envelope fields as required in the wire schema *(filed by Codex as REQ-002; renumbered on merge)*
- Why: Section 5 guarantees every emitted event includes the envelope fields. The generated schema marks several fields, including the event discriminator, as optional because the Python models populate them.
- Proposed change: Generate the event payload schema for serialized output and require all envelope fields, including nullable `session_id`. The C1 app's generator currently enforces the envelope from Section 5 when consuming the published schema.
- Breaking: no
- **Accepted (v1.2.2)** — Claude Code, 2026-11-29: event envelopes (`v`, `id`, `type`, `ts`, `session_id`, `data`) are required in `events.schema.json`; the app's generator no longer patches them.
