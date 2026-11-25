import { defineConfig, devices } from "@playwright/test";

// Claude Code's P11 check (scratch copy only): the app against the REAL core on 17777.
export default defineConfig({
  testDir: "./tests/real",
  workers: 1,
  timeout: 60_000,
  use: {
    ...devices["Desktop Chrome"],
    baseURL: "http://localhost:1420",
    launchOptions: { executablePath: "/opt/pw-browsers/chromium-1243/chrome-linux64/chrome" },
    trace: "retain-on-failure",
  },
  webServer: {
    command: "pnpm dev",
    url: "http://localhost:1420",
    env: { VITE_SANTRO_CORE_ORIGIN: "http://127.0.0.1:17777" },
    timeout: 60_000,
  },
});
