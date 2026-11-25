# Contract changelog

All changes to the Santro contract (`CONTRACT.md`, `openapi.yaml`, `events.schema.json`).
Versioning is semver: **patch** = docs only, **minor** = additive, **major** = breaking.
Every entry names the accepted `REQ-…` (if any) and the files touched.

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
