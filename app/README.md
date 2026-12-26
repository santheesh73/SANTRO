# Santro Desktop

The desktop app for Santro: a Tauri 2 shell around a React 19 + TypeScript UI. It talks to Santro
Core only through the contract (`contracts/CONTRACT.md`): REST on `http://127.0.0.1:7777/api/v1`
and the event WebSocket, with the token from `SANTRO_HOME/auth_token`.

**What's in it:** Home with the voice orb, Chat with streamed replies and live run steps,
Approvals (a global approval dialog, previews for email, shell and diffs), Activity, Memory,
Notifications, Settings (generated from the contract, plus a Desktop tab), first-run onboarding,
the tray menu, global hotkeys, native notifications, and a mini always-on-top orb.

## Run it

You need Node 24, pnpm 11, Python 3.12+ and uv. On Linux, also the
[Tauri prerequisites](https://v2.tauri.app/start/prerequisites/) (WebKitGTK and friends).

With the real core (from the repository root):

```bash
uv sync --locked
```

```bash
uv run santro
```

Then the app, in a second terminal:

```bash
cd app && pnpm install --frozen-lockfile && pnpm tauri dev
```

The app reads `auth_token` from `SANTRO_HOME` (default `~/.santro`), so it connects on its own.
Set `SANTRO_HOME` for both processes to use an isolated home.

**UI work without the core:** start the contract mock instead (`uv run python
scripts/mock_server.py`, token `dev-token`), and either `pnpm tauri dev` or, for a plain browser,
`pnpm dev` and enter `dev-token` in Settings → Core connection. The manual token lives in memory
only. Mock-only debug endpoints (voice cycles, notifications, errors) are in contract §11.

**Another port:** set `VITE_SANTRO_CORE_ORIGIN` (loopback only) before `pnpm dev`/`pnpm build`.
The core must allow the frontend's origin via CORS and expose `X-Santro-Contract`; the real core
allows `tauri://localhost`, `http://tauri.localhost` and `http://localhost:1420`.

## Build

```bash
pnpm tauri build
```

This produces the installer for your OS under `src-tauri/target/release/bundle/` (no signing,
no auto-update: Santro isn't distributed). `pnpm tauri build --no-bundle` builds just the binary.

Tauri is pinned to the 2.12 line on both sides (Rust `~2.12`, `@tauri-apps/api`/`cli` `~2.12`):
`tauri build` refuses mismatched minors, and newer releases wait for the repository's pnpm
minimum-release-age rule. The frontend uses Rollup's WebAssembly build, so it also builds on
Windows hosts that block the native Rollup module.

## Checks (before every commit)

From `app/`, after `uv sync --locked` at the root:

```bash
pnpm gen:types && pnpm typecheck && pnpm lint && pnpm format:check && pnpm test && pnpm e2e
```

- `pnpm gen:types` regenerates `src/api/*` from `contracts/` (never edit those files by hand).
- `pnpm test` runs the Vitest unit tests (`tests/unit`): hotkeys, notifications, captions,
  settings fields, approvals, memory, onboarding and more.
- `pnpm e2e` runs Playwright (`tests/e2e`) against the **mock** on port 17777. It starts and stops
  the mock itself.
- `pnpm shots` takes a screenshot of every screen and state in both themes into `SHOTS_DIR`
  (default `test-results/shots`). It checks nothing and isn't part of `pnpm e2e`.
- `E2E_TARGET=real pnpm e2e` runs the same suite against the **real core** with a scripted model
  (`scripts/e2e_smoke.py --fake --serve`). Tests that need the mock's debug endpoints or seeded
  data skip themselves and say why.
- `tests/e2e/a11y.spec.ts` runs axe-core (WCAG 2.1 AA) on every page in both themes, and a
  keyboard-only walkthrough.
- The desktop shell: `cargo fmt --check && cargo clippy --all-targets -- -D warnings && cargo
test` in `src-tauri/`.

Browser for Playwright: `SANTRO_TEST_CHROMIUM=/path/to/chrome` (a preinstalled Chromium) or
`SANTRO_TEST_BROWSER=chrome|msedge`. `SANTRO_TEST_PYTHON` points at Python if the virtual
environment isn't the repository's `.venv`.

Things only a real desktop can check (tray, global shortcuts, native notifications, windows,
autostart) are in **`QA.md`**: run it on each OS before relying on a build.

## Layout

```
src/
  api/            generated contract types + the REST client (openapi-fetch) and WebSocket
  stores/         zustand stores: connection, voice, runs, approvals, captions
  features/       one folder per page: chat, approvals, activity, memory, notifications,
                  settings (incl. DesktopTab), onboarding, orb, hotkeys
  desktop/        the Tauri bridge (tray, shortcuts, notifications, store, autostart),
                  DesktopShell, the mini window (MiniApp), desktop actions
  components/ui/  dialogs, confirm, skeletons
src-tauri/        the Rust shell: tray, mini window, single instance, window state, plugins
tests/unit/       Vitest
tests/e2e/        Playwright (mock and real core)
```

Design notes and every judgement call: `docs/ARCHITECTURE.md` (Decisions, D109 onwards for the
app).
