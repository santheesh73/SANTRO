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

## REQ-001 — Add desktop app CI
- Why: The C1 app needs a protected check for generated contract bindings and behavior against the mock server.
- Proposed change: Add an `app` job to `.github/workflows/ci.yml`. Set up Node 24 and the pnpm version pinned in `app/package.json`, sync the root Python workspace with `uv sync --locked`, then run `pnpm install --frozen-lockfile`, `pnpm gen:types`, `pnpm typecheck`, `pnpm lint`, `pnpm format:check`, `pnpm test`, `pnpm exec playwright install --with-deps chromium`, `pnpm e2e`, and `pnpm build` from `app/`. Fail if regeneration modifies the checked-in bindings. The E2E suite starts the mock itself.
- Breaking: no

## REQ-002 — Mark event envelope fields as required in the wire schema
- Why: Section 5 guarantees every emitted event includes the envelope fields. The generated schema marks several fields, including the event discriminator, as optional because the Python models populate them.
- Proposed change: Generate the event payload schema for serialized output and require all envelope fields, including nullable `session_id`. The C1 app's generator currently enforces the envelope from Section 5 when consuming the published schema.
- Breaking: no
