import { defineConfig, devices } from "@playwright/test";

export default defineConfig({
  testDir: "./tests/e2e",
  workers: 1,
  timeout: 30_000,
  use: {
    ...devices["Desktop Chrome"],
    baseURL: "http://localhost:1420",
    channel: process.env.SANTRO_TEST_BROWSER,
    // A Chromium build other than Playwright's own (e.g. a preinstalled one) for local runs.
    launchOptions: process.env.SANTRO_TEST_CHROMIUM
      ? { executablePath: process.env.SANTRO_TEST_CHROMIUM }
      : {},
    trace: "retain-on-failure",
  },
  webServer: {
    command: "pnpm dev",
    url: "http://localhost:1420",
    env: { VITE_SANTRO_CORE_ORIGIN: "http://127.0.0.1:17777" },
    timeout: 30_000,
  },
});
