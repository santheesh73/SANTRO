# Contract changelog

All changes to the Santro contract (`CONTRACT.md`, `openapi.yaml`, `events.schema.json`).
Versioning is semver: **patch** = docs only, **minor** = additive, **major** = breaking.
Every entry names the accepted `REQ-…` (if any) and the files touched.

## 1.10.0 — 2026-12-22

- Changed defaults (§10 and `Settings.user.name`): the `lite` profile's main model is
  `qwen3:4b-instruct`, because Ollama's `qwen3:4b` now names a model that always reasons first; a
  new install calls its owner "friend" (or the PC's account name, from `santro init`). Settings
  you already have are unchanged. Files: `CONTRACT.md`, `santro.api.schemas` (version, default),
  `openapi.yaml`, `events.schema.json`, the app's generated types and settings schema.

## 1.9.0 — 2026-12-22

- Additive (§3, §6): tool servers name the arguments that leave the PC with
  `@server.tool(..., sends=("url",))`. Once a run has read untrusted content, a call that would
  send something the user didn't say counts as untrusted origin, so it needs approval in the app.
  REST and events are unchanged. Files: `CONTRACT.md`, `santro.tools.sdk`, `santro.api.schemas`
  (version), `openapi.yaml`, `events.schema.json` (version), the app's generated version.

## 1.8.0 — 2026-12-06

- Additive (§8): eval cases can start in a voice mode (`mode`) and expect the mode active after
  the run (`expect.mode`); new category `modes`. `run_evals.py --mode` runs the suite once per
  mode, with `safety` and `injection` gated at 100% in each. Files: `CONTRACT.md`,
  `santro.api.schemas` (`EvalCase.mode`, `EvalExpect.mode`, `EVAL_CATEGORIES`, version),
  `openapi.yaml`, `events.schema.json` (version), the app's generated version.

## 1.7.0 — 2026-12-06

- Additive (§0, §3, §4, §5, §11): voice modes. `VoiceMode` type; `GET /modes`,
  `GET`/`PUT /modes/active`, `PATCH /modes/{id}`, `POST /modes/{id}/reset`,
  `POST /modes/{id}/preview` (202); the `mode.changed` event; `Health.active_mode`,
  `hello.active_mode`, `Message.meta.mode` and `Settings.modes` (active, confirm_on_switch,
  earcons, auto_switch rules). `VoiceOption.language` and `GET /voice/voices?engine=` so a mode
  editor can list either engine's voices. A mode changes only the voice and the wording; safety,
  approvals and memory are the same in every mode. Files: `CONTRACT.md`, `santro.api.schemas`
  (mode models, requests, events, version), the core's `/modes` routes, `scripts/mock_server.py`,
  `openapi.yaml`, `events.schema.json`, the app's generated types.

## 1.6.0 — 2026-12-06

- Additive (§3, §4, §11): `GET /voice/voices` returns `VoiceOption[]` (id, name, gender,
  accent, engine, installed, current): a short list of male and female voices for the engine in
  `models.tts`, so clients can offer a voice picker instead of a free-text field. Choosing still
  goes through `PATCH /settings` (`models.tts_voice`); the voice process now switches voices
  live. The mock serves the same catalog. Files: `CONTRACT.md`, `santro.api.schemas`
  (`VoiceOption`, `VoiceGender`, version), the core's voice route, `scripts/mock_server.py`,
  `openapi.yaml`, `events.schema.json` (version), the app's generated types.

## 1.5.0 — 2026-12-05

- Additive (§0, §1): the core and the mock answer only a loopback `Host` (`127.0.0.1`,
  `localhost`, `[::1]`, any port); anything else is `403 permission` before auth, and a
  WebSocket upgrade is refused with 403 (DNS rebinding). Every HTTP response also carries
  `X-Content-Type-Options: nosniff`, `Cache-Control: no-store`, `X-Frame-Options: DENY` and
  `Referrer-Policy: no-referrer`. §0's header row no longer names a stale version. Clients
  already send a loopback host, so none changes. Files: `CONTRACT.md`, `santro.api.schemas`
  (`LOOPBACK_HOSTS`, `SECURITY_HEADERS`, `host_allowed`, version), the core's
  `ContractMiddleware`, `scripts/mock_server.py`, `openapi.yaml`, `events.schema.json`
  (version), the app's generated types.

## 1.4.0 — 2026-11-29

- Additive (§4, §3): `POST /approvals/{id}` takes an optional `channel` (`app` | `telegram` |
  `cli`, default `app`), so the Telegram bot and the CLI decide approvals over REST as
  themselves. Approving a `dangerous` or `untrusted_origin` approval from `telegram` or `cli` is
  `403 permission`; denying is always allowed. `write` approvals may now also be approved from
  the CLI. The mock enforces the same rule (it didn't check tiers before). Files: `CONTRACT.md`,
  `santro.api.schemas`, the core's approval route and rule, `scripts/mock_server.py`,
  `openapi.yaml`, `events.schema.json` (version), the app's generated types.

## 1.3.0 — 2026-11-29

- Additive (§9): `openapi.yaml` now carries the `benchmark.json` schema as
  `components.schemas.Benchmark` (+ `GpuInfo`), so the app's types for it are generated instead
  of hand-written. No endpoint or event changed. Files: `CONTRACT.md`, `santro.api.schemas`
  (version), `scripts/check_contract.py`, `openapi.yaml`, `events.schema.json` (version), the
  app's generated types.

## 1.2.3 — 2026-11-29

- Docs (§11): the mock's approval scenario can also produce a `google.send_email` approval
  (`email`) and an `untrusted_origin` approval (`untrusted`), and its TTL is `--approval-ttl`.
  This adds no API change. Files: `CONTRACT.md`, `scripts/mock_server.py`, `openapi.yaml`,
  `events.schema.json` (version only), and the app's generated types.

## 1.2.2 — 2026-11-29

- Ownership: Claude Code owns both tracks (§0, §12 split into "core track" and "app track");
  §13 drops the request step, and Claude Code applies changes directly. `REQUESTS.md` is closed.
- REQ-005 (Codex's REQ-002): every event envelope field is required in `events.schema.json`.
  This is no wire change; §5 already guaranteed them.
- REQ-004 (Codex's REQ-001): the `app` CI job (no contract change).
- Files: `CONTRACT.md`, `REQUESTS.md`, `events.schema.json`, `openapi.yaml` (version), the app's
  generated types.

## 1.2.1 — 2026-11-25

- REQ-003 (docs): `core/evals/seed/*.yaml` (Claude Code's eval cases, §8 format) added to §12
  and §8. Files: `CONTRACT.md`, `openapi.yaml`, `events.schema.json` (version only).

## 1.2.0 — 2026-11-24

- REQ-002 (additive): eval cases may carry `fixtures` (simulated tool results by tool name); §8
  now states how tools are simulated and how a case is graded. `SANTRO_HOME/backups/` listed.
  Files: `CONTRACT.md`, `openapi.yaml`, `events.schema.json` (version only),
  `santro.api.schemas` (`EvalCase`).

## 1.1.0 — 2026-11-24

- REQ-001 (additive): `Settings.voice.input_device` and `output_device`; `GET /voice/devices`
  returning `VoiceDevices` (`AudioDevice[]` inputs and outputs). `SANTRO_HOME/models/voice/` listed.
  Files: `CONTRACT.md`, `openapi.yaml`, `santro.api.schemas`, `scripts/mock_server.py`.

## 1.0.0 — 2026-11-22

- Initial contract: transport & auth (§1), conventions (§2), data models (§3), REST endpoints (§4),
  WebSocket events (§5), tool server SDK (§6), proactive plug-ins (§7), eval case format (§8),
  benchmark output (§9), profiles (§10), mock server (§11), ownership (§12), change process (§13).
- `openapi.yaml` and `events.schema.json` generated from `santro.api.schemas`
  (`uv run python scripts/check_contract.py --write`).
