# Contract change requests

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
