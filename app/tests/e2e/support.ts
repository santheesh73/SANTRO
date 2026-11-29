// Shared e2e helpers: start the contract mock on 17777, sign in, and call the core's REST API.
import { spawn } from "node:child_process";
import type { ChildProcess } from "node:child_process";
import { once } from "node:events";
import { setTimeout as delay } from "node:timers/promises";
import { fileURLToPath } from "node:url";
import { expect } from "@playwright/test";
import type { APIRequestContext, Page } from "@playwright/test";

export const root = fileURLToPath(new URL("../../../", import.meta.url));
export const origin = "http://127.0.0.1:17777";
export const api = `${origin}/api/v1`;
export const healthUrl = `${api}/health`;
export const mockToken = "dev-token";
export const auth = { Authorization: `Bearer ${mockToken}` };
let server: ChildProcess | undefined;

export async function startMock(extraArgs: string[] = []) {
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
  const args = [
    "scripts/mock_server.py",
    "--port",
    "17777",
    "--speed",
    "0.75",
    "--no-token-file",
    ...extraArgs,
  ];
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

export async function stopMock() {
  const child = server;
  server = undefined;
  if (!child?.pid || child.exitCode !== null || child.signalCode !== null) return;
  const exited = once(child, "exit");
  child.kill();
  await exited;
}

export async function signIn(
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

export async function postMock(request: APIRequestContext, path: string) {
  const response = await request.post(`${api}${path}`, { headers: auth });
  expect(response.ok()).toBe(true);
}

export async function getJson<T>(request: APIRequestContext, path: string): Promise<T> {
  const response = await request.get(`${api}${path}`, { headers: auth });
  expect(response.ok(), `${path}: ${response.status()}`).toBe(true);
  return (await response.json()) as T;
}

/** Send a chat message from the Chat page. */
export async function sendChat(page: Page, text: string) {
  await page.getByLabel("Message Santro").fill(text);
  await page.getByRole("button", { name: "Send" }).click();
}
