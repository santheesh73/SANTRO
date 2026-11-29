// Shared e2e helpers: start a core on 17777, sign in, and call the core's REST API.
//
// E2E_TARGET=mock (default): the contract mock (scripts/mock_server.py).
// E2E_TARGET=real: the real core with a scripted model (scripts/e2e_smoke.py --fake --serve);
// specs that need the mock's debug endpoints or scripts skip themselves there (`mockOnly`).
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
export const target: "mock" | "real" = process.env.E2E_TARGET === "real" ? "real" : "mock";
export const onReal = target === "real";
/** The token of the core under test ("dev-token" for the mock; read from the real core). */
export let mockToken = "dev-token";
export const authHeaders = () => ({ Authorization: `Bearer ${mockToken}` });
let server: ChildProcess | undefined;

/** Skip a test on the real core, with the mock-only feature it needs. */
export function mockOnly(
  testApi: { skip: (condition: boolean, reason: string) => void },
  why: string,
) {
  testApi.skip(onReal, `needs the mock's ${why}`);
}

function python() {
  return (
    process.env.SANTRO_TEST_PYTHON ??
    fileURLToPath(
      new URL(
        process.platform === "win32"
          ? "../../../.venv/Scripts/python.exe"
          : "../../../.venv/bin/python",
        import.meta.url,
      ),
    )
  );
}

/** The real core with a scripted model; resolves once it prints its token. */
async function startRealCore() {
  const child = spawn(python(), ["scripts/e2e_smoke.py", "--fake", "--serve", "--port", "17777"], {
    cwd: root,
    windowsHide: true,
    stdio: ["ignore", "pipe", "pipe"],
  });
  server = child;
  let output = "";
  let error = "";
  child.stderr?.setEncoding("utf8").on("data", (data: string) => {
    error += data;
  });
  const ready = new Promise<string>((resolve, reject) => {
    child.stdout?.setEncoding("utf8").on("data", (data: string) => {
      output += data;
      const line = output.split("\n").find((entry) => entry.trim().startsWith("{"));
      if (line) resolve((JSON.parse(line) as { token: string }).token);
    });
    child.on("exit", (code) => reject(new Error(`The real core exited (${code}). ${error}`)));
  });
  const token = await Promise.race([
    ready,
    delay(120_000).then(() => {
      throw new Error(`The real core did not start on port 17777. ${error}`);
    }),
  ]);
  mockToken = token;
}

export async function startMock(extraArgs: string[] = []) {
  if (onReal) return startRealCore();
  const alreadyBound = await fetch(healthUrl).then(
    () => true,
    () => false,
  );
  if (alreadyBound) throw new Error("The test mock port 17777 is already occupied.");
  const args = [
    "scripts/mock_server.py",
    "--port",
    "17777",
    "--speed",
    "0.75",
    "--no-token-file",
    ...extraArgs,
  ];
  const child = spawn(python(), args, {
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
  // The real core's launcher stops the core cleanly on Ctrl+C (SIGINT); a plain kill could
  // leave the core process running.
  child.kill(onReal && process.platform !== "win32" ? "SIGINT" : "SIGTERM");
  const stopped = await Promise.race([exited.then(() => true), delay(30_000).then(() => false)]);
  if (!stopped) {
    child.kill("SIGKILL");
    await exited;
  }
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
    const skip = page.getByRole("button", { name: "Skip setup" });
    if (await skip.isVisible().catch(() => false)) await skip.click();
  }
}

export async function postMock(request: APIRequestContext, path: string) {
  const response = await request.post(`${api}${path}`, { headers: authHeaders() });
  expect(response.ok()).toBe(true);
}

export async function getJson<T>(request: APIRequestContext, path: string): Promise<T> {
  const response = await request.get(`${api}${path}`, { headers: authHeaders() });
  expect(response.ok(), `${path}: ${response.status()}`).toBe(true);
  return (await response.json()) as T;
}

/** Send a chat message from the Chat page. */
export async function sendChat(page: Page, text: string) {
  await page.getByLabel("Message Santro").fill(text);
  await page.getByRole("button", { name: "Send" }).click();
}
