import { spawn } from "node:child_process";
import type { ChildProcess } from "node:child_process";
import { once } from "node:events";
import { setTimeout as delay } from "node:timers/promises";
import { fileURLToPath } from "node:url";
import { expect, test } from "@playwright/test";
import type { APIRequestContext, Page } from "@playwright/test";
import { contractVersion } from "../../src/api/version";

const root = fileURLToPath(new URL("../../../", import.meta.url));
const origin = "http://127.0.0.1:17777";
const healthUrl = `${origin}/api/v1/health`;
const mockToken = "dev-token";
let server: ChildProcess | undefined;

async function startMock() {
  const alreadyBound = await fetch(healthUrl).then(
    () => true,
    () => false,
  );
  if (alreadyBound) throw new Error("The test mock port 17777 is already occupied.");
  const python =
    process.env.SANTRO_TEST_PYTHON ??
    fileURLToPath(
      new URL(
        process.platform === "win32"
          ? "../../../.venv/Scripts/python.exe"
          : "../../../.venv/bin/python",
        import.meta.url,
      ),
    );
  const args = ["scripts/mock_server.py", "--port", "17777", "--speed", "0.75", "--no-token-file"];
  const child = spawn(python, args, {
    cwd: root,
    windowsHide: true,
    stdio: ["ignore", "pipe", "pipe"],
  });
  server = child;
  let error = "";
  child.stderr?.setEncoding("utf8").on("data", (data: string) => {
    error += data;
  });
  child.stdout?.resume();
  child.on("error", (cause) => {
    error += cause.message;
  });

  for (let attempt = 0; attempt < 125; attempt += 1) {
    if (error && (child.exitCode !== null || child.pid === undefined)) break;
    const response = await fetch(healthUrl).catch(() => null);
    if (response?.ok) return;
    await delay(100);
  }
  throw new Error(`The Santro mock did not start on port 17777. ${error}`);
}

async function stopMock() {
  const child = server;
  server = undefined;
  if (!child?.pid || child.exitCode !== null || child.signalCode !== null) return;
  const exited = once(child, "exit");
  child.kill();
  await exited;
}

async function signIn(
  page: Page,
  token = mockToken,
  options: { completeOnboarding?: boolean } = {},
) {
  await page.goto("/#/settings");
  await page.getByLabel("Manual access token").fill(token);
  await page.getByRole("button", { name: "Connect", exact: true }).click();
  if (token === mockToken && options.completeOnboarding !== false) {
    await expect(page.getByText("Core online", { exact: true })).toBeVisible();
    const continueButton = page.getByRole("button", { name: "Continue to Santro" });
    if (await continueButton.isVisible().catch(() => false)) await continueButton.click();
  }
}

async function postMock(request: APIRequestContext, path: string) {
  const response = await request.post(`${origin}/api/v1${path}`, {
    headers: { Authorization: `Bearer ${mockToken}` },
  });
  expect(response.ok()).toBe(true);
}

test.beforeAll(startMock);
test.afterAll(stopMock);

test("shows first-run profile and voice setup before continuing", async ({ page }) => {
  await signIn(page, mockToken, { completeOnboarding: false });
  await expect(page.getByRole("dialog", { name: "Set up Santro" })).toBeVisible();
  await expect(page.getByText("Recommended profile")).toBeVisible();
  await page.getByLabel("City").fill("Chennai");
  await page.getByRole("button", { name: "Save profile" }).click();
  await expect(page.getByText("Profile saved.", { exact: true })).toBeVisible();
  await page.getByRole("button", { name: "Continue to Santro" }).click();
  await expect(page.getByRole("dialog", { name: "Set up Santro" })).toHaveCount(0);
});

test("reads the handshake and displays all six voice states", async ({ page, request }) => {
  await signIn(page);
  await expect(page.getByText("Core online", { exact: true })).toBeVisible();
  await page.getByRole("link", { name: "Home", exact: true }).click();
  await expect(page.getByRole("region", { name: "Core details" })).toContainText(contractVersion);
  await expect(page.getByText("Ready to listen")).toBeVisible();
  const orb = page.getByTestId("voice-orb");
  await postMock(request, "/mock/voice-cycle");
  for (const state of ["listening", "thinking", "speaking", "idle"]) {
    await expect(orb).toHaveAttribute("data-state", state);
  }
  await postMock(request, "/voice/mute");
  await expect(orb).toHaveAttribute("data-state", "muted");
  await postMock(request, "/voice/stop");
  await expect(orb).toHaveAttribute("data-state", "disabled");
  await postMock(request, "/voice/start");
});

test("recovers automatically after the mock process stops and restarts", async ({ page }) => {
  await signIn(page);
  await expect(page.getByText("Core online", { exact: true })).toBeVisible();
  await page.getByRole("link", { name: "Home", exact: true }).click();
  try {
    await stopMock();
    await expect(page.getByText("Core offline", { exact: true }).first()).toBeVisible();
    await expect(page.getByText("uv run python -m santro")).toBeVisible();
  } finally {
    await startMock();
  }
  await expect(page.getByText("Core online", { exact: true })).toBeVisible({ timeout: 12_000 });
  await expect(page.getByText("Ready to listen")).toBeVisible();
});

test("blocks navigation when REST reports an incompatible major version", async ({ page }) => {
  await page.route(healthUrl, async (route) => {
    const response = await route.fetch();
    await route.fulfill({
      response,
      headers: { ...response.headers(), "x-santro-contract": "2.0.0" },
    });
  });
  await page.goto("/");
  await expect(page.getByRole("heading", { name: "Core/App version mismatch" })).toBeVisible();
  await expect(page.getByRole("link", { name: "Settings" })).toHaveCount(0);
  await expect(page.getByRole("button", { name: "Open navigation" })).toBeDisabled();
});

test("recovers from an invalid token and persists the chosen theme", async ({ page }) => {
  await signIn(page, "invalid-token");
  await expect(page.getByText("Core offline", { exact: true })).toBeVisible();
  await signIn(page);
  await expect(page.getByText("Core online", { exact: true })).toBeVisible();
  await page.getByRole("button", { name: "Use light theme" }).click();
  await expect(page.locator("html")).toHaveAttribute("data-theme", "light");
  await page.keyboard.press("ControlOrMeta+k");
  await expect(page.getByRole("dialog", { name: "Jump to" })).toBeVisible();
  await page.getByRole("dialog").getByRole("button", { name: "Home" }).click();
  await expect(page.getByRole("heading", { name: "Home" })).toBeVisible();
  await page.reload();
  await expect(page.locator("html")).toHaveAttribute("data-theme", "light");
});

test("streams replies and run steps, and cancels a slow run", async ({ page }) => {
  await signIn(page);
  await expect(page.getByText("Core online", { exact: true })).toBeVisible();
  await page.getByRole("link", { name: "Chat", exact: true }).click();
  await page.getByLabel("Message Santro").fill("hello from chat");
  await page.getByRole("button", { name: "Send" }).click();
  await expect(page.getByText("Here's what I found about", { exact: false })).toBeVisible();
  await expect(page.getByLabel("Live run")).toContainText("Recalled 2 relevant memories");
  await page.getByLabel("Message Santro").fill("slow please");
  await page.getByRole("button", { name: "Send" }).click();
  await expect(page.getByRole("button", { name: "Cancel run" })).toBeVisible();
  await expect(page.getByLabel("Live run")).toContainText("step 1/10");
  await page.getByRole("button", { name: "Cancel run" }).click();
  await expect(page.getByText("cancelled", { exact: true })).toBeVisible();
  await page.getByLabel("Message Santro").fill("continue after cancellation");
  await expect(page.getByRole("button", { name: "Send" })).toBeEnabled();
  await page.getByLabel("Message Santro").fill("fail this run");
  await page.getByRole("button", { name: "Send" }).click();
  await expect(page.getByLabel("Live run")).toContainText("failed");
});
