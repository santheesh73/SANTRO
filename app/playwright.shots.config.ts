// Screenshots of every screen and state, in both themes (docs/features/ignition-redesign).
//   SHOTS_DIR=../docs/features/ignition-redesign/before pnpm shots
// Not part of `pnpm e2e`: it records how the app looks, it doesn't check anything.
import { defineConfig } from "@playwright/test";
import base from "./playwright.config";

export default defineConfig({
  ...base,
  testDir: "./tests/shots",
  timeout: 90_000,
  use: {
    ...base.use,
    // The desktop window's default size (src-tauri/tauri.conf.json), at a sharp scale.
    viewport: { width: 1160, height: 820 },
    deviceScaleFactor: 2,
    trace: "off",
    actionTimeout: 8_000,
  },
});
