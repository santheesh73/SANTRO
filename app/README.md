# Santro Desktop

This branch contains the C1 desktop shell, local core connection and voice visualization. Home and Settings are available. The other navigation entries are reserved for later phases.

## Run locally

Use Node 24, pnpm 11, Python 3.12 or newer, and uv. From the repository root, start the contract mock.

```sh
uv sync --locked
uv run python scripts/mock_server.py
```

In a second terminal, start the desktop app.

```sh
cd app
pnpm install --frozen-lockfile
pnpm tauri dev
```

The desktop app reads `auth_token` from `SANTRO_HOME`, which defaults to `~/.santro`. Set the environment variable for both processes to use an isolated home. For browser development, run `pnpm dev` and enter `dev-token` in Settings. The manual override lives in memory and clears when the app restarts. The theme preference persists locally.

The default core origin is `http://127.0.0.1:7777`. Set `VITE_SANTRO_CORE_ORIGIN` before launching or building to use a different loopback port. The core must authorize the frontend's origin via CORS and expose `X-Santro-Contract`.

## Verify

Run these commands from `app/` after `uv sync --locked` at the root.

```sh
pnpm gen:types
pnpm typecheck
pnpm lint
pnpm format:check
pnpm test
pnpm exec playwright install chromium
pnpm e2e
pnpm build
```

The E2E suite starts and stops a separate mock process on port 17777. Set `SANTRO_TEST_BROWSER=chrome` or `msedge` to use an installed browser. Set `SANTRO_TEST_PYTHON` to the Python executable if the repository virtual environment lives outside `.venv`.

The frontend uses Rollup's official WebAssembly distribution so the build can run on Windows hosts that restrict the native Rollup module.

For a native package, install the [Tauri desktop prerequisites](https://v2.tauri.app/start/prerequisites/) for your OS and run `pnpm tauri build`. To lint Rust, run `cargo clippy --manifest-path src-tauri/Cargo.toml --all-targets -- -D warnings` from `app/`.

### Desktop smoke check

1. Start the mock and run `pnpm tauri dev`. Confirm Home shows **Core online**, contract `1.0.0`, and **Ready to listen** without entering a manual token.
2. Stop the mock. Confirm the app shows **Core offline** and the start command. Restart the mock and confirm the app reconnects.
3. Press Ctrl+K or Cmd+K to open navigation, then use the keyboard to open Settings. Switch themes and reopen the app to confirm the preference persists.
